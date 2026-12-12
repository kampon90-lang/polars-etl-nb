use axum::response::sse::Event;
use futures_core::Stream;
use serde_json::Value;
use std::{
    convert::Infallible,
    fs,
    path::{Path, PathBuf},
    pin::Pin,
    process::Stdio,
    sync::{Mutex as StdMutex, atomic::AtomicBool},
    task::{Context, Poll},
    time::{SystemTime, UNIX_EPOCH},
};
use sysinfo::System;
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines},
    process::{Child, ChildStdin, ChildStdout, Command},
    sync::{Mutex as TokioMutex, mpsc},
};

const PROTO_PREFIX: &str = "__NB_JSON__:";

pub(crate) struct SseChannelStream {
    pub(crate) rx: mpsc::UnboundedReceiver<Result<Event, Infallible>>,
}

impl Stream for SseChannelStream {
    type Item = Result<Event, Infallible>;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        self.rx.poll_recv(cx)
    }
}

pub(crate) struct PythonWorker {
    child: Child,
    pub(crate) pid: Option<u32>,
    stdin: ChildStdin,
    stdout_lines: Lines<BufReader<ChildStdout>>,
    pub(crate) polars_version: String,
    pub(crate) interrupt_file: PathBuf,
}

impl PythonWorker {
    pub(crate) async fn spawn(
        python_bin: &Path,
        worker_script: &Path,
        runtime_dir: &Path,
    ) -> Result<Self, String> {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let interrupt_file = runtime_dir.join(format!(".nb_interrupt_{stamp}.flag"));
        let _ = fs::remove_file(&interrupt_file);

        let mut cmd = Command::new(python_bin);
        cmd.arg("-I")
            .arg("-X")
            .arg("utf8")
            .arg("-u")
            .arg(worker_script)
            .env_remove("PYTHONPATH")
            .env_remove("PYTHONHOME")
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONNOUSERSITE", "1")
            .env("NB_INTERRUPT_FILE", &interrupt_file)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        #[cfg(windows)]
        {
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("ไม่สามารถเปิดโปรเซส Python ได้: {e}"))?;

        let pid = child.id();
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "ไม่สามารถเชื่อมต่อ stdin ของ Python Worker".to_string())?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "ไม่สามารถเชื่อมต่อ stdout ของ Python Worker".to_string())?;

        if let Some(stderr) = child.stderr.take() {
            tokio::spawn(async move {
                let mut reader = BufReader::new(stderr).lines();
                while let Ok(Some(line)) = reader.next_line().await {
                    eprintln!("[python-worker] {line}");
                }
            });
        }

        let mut stdout_lines = BufReader::new(stdout).lines();
        let ready_payload = read_protocol_json(&mut stdout_lines).await?;
        if ready_payload.get("status").and_then(|v| v.as_str()) != Some("ready") {
            return Err(format!("Worker ส่งสถานะเริ่มต้นผิดปกติ: {ready_payload}"));
        }

        let polars_version = ready_payload
            .get("polars_version")
            .and_then(|v| v.as_str())
            .unwrap_or("unknown")
            .to_string();

        Ok(Self {
            child,
            pid,
            stdin,
            stdout_lines,
            polars_version,
            interrupt_file,
        })
    }

    async fn send_payload(&mut self, payload_obj: &Value) -> Result<(), String> {
        let payload = serde_json::to_string(payload_obj)
            .map_err(|e| format!("แปลงคำสั่งเป็น JSON ไม่สำเร็จ: {e}"))?;

        self.stdin
            .write_all(payload.as_bytes())
            .await
            .map_err(|e| format!("ส่งข้อมูลไปยัง Python Worker ล้มเหลว: {e}"))?;
        self.stdin
            .write_all(b"\n")
            .await
            .map_err(|e| format!("ส่ง newline ไปยัง Python Worker ล้มเหลว: {e}"))?;
        self.stdin
            .flush()
            .await
            .map_err(|e| format!("flush ข้อมูลไปยัง Python Worker ล้มเหลว: {e}"))?;
        Ok(())
    }

    pub(crate) async fn request(&mut self, payload_obj: &Value) -> Result<Value, String> {
        self.send_payload(payload_obj).await?;
        read_protocol_json(&mut self.stdout_lines).await
    }

    pub(crate) async fn request_stream<F>(&mut self, payload_obj: &Value, mut on_event: F) -> Result<(), String>
    where
        F: FnMut(Value),
    {
        self.send_payload(payload_obj).await?;
        loop {
            let msg = read_protocol_json(&mut self.stdout_lines).await?;
            let is_done = match msg.get("event").and_then(|v| v.as_str()) {
                Some("done") => true,
                None => true,
                _ => false,
            };
            on_event(msg);
            if is_done {
                return Ok(());
            }
        }
    }

    pub(crate) async fn shutdown(&mut self) {
        let _ = fs::remove_file(&self.interrupt_file);
        let _ = self.child.kill().await;
        let _ = self.child.wait().await;
    }
}

async fn read_protocol_json(
    stdout_lines: &mut Lines<BufReader<ChildStdout>>,
) -> Result<Value, String> {
    while let Some(line) = stdout_lines
        .next_line()
        .await
        .map_err(|e| format!("อ่านผลลัพธ์จาก Python Worker ล้มเหลว: {e}"))?
    {
        if let Some(raw_json) = line.strip_prefix(PROTO_PREFIX) {
            return serde_json::from_str::<Value>(raw_json)
                .map_err(|e| format!("แปลง JSON จาก Python Worker ไม่สำเร็จ: {e}"));
        }
    }
    Err("Python Worker ปิดตัวลงกะทันหัน".to_string())
}

pub(crate) struct AppState {
    pub(crate) runtime_dir: PathBuf,
    pub(crate) workspace_dir: PathBuf,
    pub(crate) autosave_file: PathBuf,
    pub(crate) python_bin: PathBuf,
    pub(crate) worker_script: PathBuf,
    pub(crate) session_token: String,
    pub(crate) bound_port: u16,
    pub(crate) worker: TokioMutex<Option<PythonWorker>>,
    pub(crate) active_pid: StdMutex<Option<u32>>,
    pub(crate) active_interrupt_file: StdMutex<Option<PathBuf>>,
    pub(crate) interrupted: AtomicBool,
    pub(crate) sys: StdMutex<System>,
}

impl AppState {
    pub(crate) fn clear_stale_interrupt_flag(&self) {
        if let Some(ref p) = *self.active_interrupt_file.lock().unwrap() {
            let _ = fs::remove_file(p);
        }
    }

    pub(crate) async fn send_worker_action(&self, payload: Value) -> Result<Value, String> {
        let mut guard = self.worker.lock().await;
        if guard.is_none() {
            let w = PythonWorker::spawn(&self.python_bin, &self.worker_script, &self.runtime_dir)
                .await?;
            *self.active_pid.lock().unwrap() = w.pid;
            *self.active_interrupt_file.lock().unwrap() = Some(w.interrupt_file.clone());
            *guard = Some(w);
        }

        let res = guard.as_mut().unwrap().request(&payload).await;
        if res.is_err() {
            if let Some(mut dead) = guard.take() {
                dead.shutdown().await;
            }
            *self.active_pid.lock().unwrap() = None;
            *self.active_interrupt_file.lock().unwrap() = None;
        }
        res
    }
}

