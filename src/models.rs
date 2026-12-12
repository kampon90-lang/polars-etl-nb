use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
pub(crate) struct CodeRequest {
    pub(crate) code: String,
    #[serde(default)]
    pub(crate) cell_type: Option<String>,
    #[serde(default)]
    pub(crate) sql_var: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct CompleteRequest {
    pub(crate) code: String,
    pub(crate) line: usize,
    pub(crate) ch: usize,
    #[serde(default)]
    pub(crate) cell_type: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct DirectSaveFileRequest {
    pub(crate) path: String,
    pub(crate) content: String,
}

fn default_table_limit() -> usize {
    100
}

#[derive(Deserialize)]
pub(crate) struct TableQueryRequest {
    pub(crate) var_name: String,
    #[serde(default)]
    pub(crate) offset: usize,
    #[serde(default = "default_table_limit")]
    pub(crate) limit: usize,
    #[serde(default)]
    pub(crate) sort_col: Option<String>,
    #[serde(default)]
    pub(crate) sort_desc: bool,
    #[serde(default)]
    pub(crate) search: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct ProfileRequest {
    pub(crate) var_name: String,
}

#[derive(Deserialize)]
pub(crate) struct VarNameRequest {
    pub(crate) name: String,
}

#[derive(Deserialize)]
pub(crate) struct PathRequest {
    pub(crate) path: String,
}

#[derive(Deserialize)]
pub(crate) struct PickFileRequest {
    pub(crate) initial_dir: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct SaveFileRequest {
    pub(crate) default_name: String,
    pub(crate) extension: String,
    pub(crate) content: String,
    pub(crate) initial_dir: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct ExportRequest {
    pub(crate) var_name: String,
    pub(crate) format: String,
    #[serde(default)]
    pub(crate) initial_dir: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct FsQuery {
    pub(crate) path: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct InterruptRequest {
    #[serde(default)]
    pub(crate) force: bool,
}

#[derive(Serialize)]
pub(crate) struct ResetResponse {
    pub(crate) ok: bool,
    pub(crate) polars_version: Option<String>,
    pub(crate) error: Option<String>,
}
