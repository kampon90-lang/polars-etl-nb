use axum::{
    extract::State,
    http::header,
    response::{Html, IntoResponse},
};
use std::sync::Arc;

use crate::worker::AppState;

const CODEMIRROR_CSS: &str = include_str!("../assets/codemirror.css");
const CODEMIRROR_JS: &str = include_str!("../assets/codemirror.js");

const VEGA_JS: &str = include_str!("../assets/vendor/vega.min.js");
const VEGA_LITE_JS: &str = include_str!("../assets/vendor/vega-lite.min.js");
const VEGA_EMBED_JS: &str = include_str!("../assets/vendor/vega-embed.min.js");
const LEAFLET_JS: &str = include_str!("../assets/vendor/leaflet.js");
const LEAFLET_CSS: &str = include_str!("../assets/vendor/leaflet.css");
const LEAFLET_HEAT_JS: &str = include_str!("../assets/vendor/leaflet-heat.js");

const INDEX_HTML: &str = include_str!("web/index.html");
const APP_CSS: &str = include_str!("web/app.css");
const CORE_JS: &str = include_str!("web/core.js");
const RENDERERS_JS: &str = include_str!("web/renderers.js");
const CELLS_JS: &str = include_str!("web/cells.js");
const LOADER_JS: &str = include_str!("web/loader.js");
const NOTEBOOK_IO_JS: &str = include_str!("web/notebook_io.js");
const REPORT_JS: &str = include_str!("web/report.js");

pub(crate) const WORKER_FILES: &[(&str, &str)] = &[
    ("worker.py", include_str!("worker_py/worker.py")),
    ("nb_worker/__init__.py", include_str!("worker_py/nb_worker/__init__.py")),
    ("nb_worker/state.py", include_str!("worker_py/nb_worker/state.py")),
    ("nb_worker/display.py", include_str!("worker_py/nb_worker/display.py")),
    ("nb_worker/gis_viz.py", include_str!("worker_py/nb_worker/gis_viz.py")),
    ("nb_worker/epi.py", include_str!("worker_py/nb_worker/epi.py")),
    ("nb_worker/execution.py", include_str!("worker_py/nb_worker/execution.py")),
    ("nb_worker/formatter.py", include_str!("worker_py/nb_worker/formatter.py")),
    ("nb_worker/autocomplete.py", include_str!("worker_py/nb_worker/autocomplete.py")),
    ("nb_worker/table_export.py", include_str!("worker_py/nb_worker/table_export.py")),
];

pub(crate) async fn index_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let rendered = INDEX_HTML.replace("%%NB_SESSION_TOKEN%%", &state.session_token);
    Html(rendered)
}

pub(crate) async fn app_css_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "text/css; charset=utf-8")], APP_CSS)
}

pub(crate) async fn core_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], CORE_JS)
}

pub(crate) async fn renderers_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], RENDERERS_JS)
}

pub(crate) async fn cells_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], CELLS_JS)
}

pub(crate) async fn loader_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], LOADER_JS)
}

pub(crate) async fn notebook_io_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], NOTEBOOK_IO_JS)
}

pub(crate) async fn report_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], REPORT_JS)
}

pub(crate) async fn codemirror_css_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "text/css; charset=utf-8")], CODEMIRROR_CSS)
}

pub(crate) async fn codemirror_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], CODEMIRROR_JS)
}

pub(crate) async fn vega_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], VEGA_JS)
}

pub(crate) async fn vega_lite_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], VEGA_LITE_JS)
}

pub(crate) async fn vega_embed_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], VEGA_EMBED_JS)
}

pub(crate) async fn leaflet_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], LEAFLET_JS)
}

pub(crate) async fn leaflet_css_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "text/css; charset=utf-8")], LEAFLET_CSS)
}

pub(crate) async fn leaflet_heat_js_handler() -> impl IntoResponse {
    ([(header::CONTENT_TYPE, "application/javascript; charset=utf-8")], LEAFLET_HEAT_JS)
}
