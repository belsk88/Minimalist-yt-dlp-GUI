mod logic;

use base64::{engine::general_purpose::STANDARD, Engine};
use logic::{
    build_format, fmt_duration, fmt_eta, fmt_speed, parse_line, quality_height, Ev, ParseState,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::env;
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{mpsc, Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

const APP_NAME: &str = "Minimalist yt-dlp GUI";
const QUALITIES: [&str; 5] = ["Melhor", "1080p", "720p", "480p", "360p"];

const YTDLP_URL: &str = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe";
const YTDLP_SUMS_URL: &str = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS";
// Tenta na ordem; os dois pacotes trazem ffmpeg.exe e ffprobe.exe em .../bin/
const FFMPEG_ZIPS: [&str; 2] = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/latest/download/ffmpeg-master-latest-win64-gpl.zip",
];

// ====================================================================
//  Estado da tarefa em andamento (download, atualização ou preparação)
// ====================================================================
struct RunState {
    running: bool,
    cancelled: bool,
    pid: Option<u32>,
}

static RUN: Mutex<RunState> = Mutex::new(RunState { running: false, cancelled: false, pid: None });

fn run_state() -> MutexGuard<'static, RunState> {
    RUN.lock().unwrap_or_else(|e| e.into_inner())
}

/// Marca que uma tarefa começou. Devolve false se já havia outra em andamento.
fn begin_run() -> bool {
    let mut r = run_state();
    if r.running {
        return false;
    }
    r.running = true;
    r.cancelled = false;
    r.pid = None;
    true
}

/// Marca o fim da tarefa e devolve se ela foi cancelada.
fn finish_run() -> bool {
    let mut r = run_state();
    let cancelled = r.cancelled;
    r.running = false;
    r.pid = None;
    cancelled
}

fn is_cancelled() -> bool {
    run_state().cancelled
}

fn kill_tree(pid: u32) {
    let p = pid.to_string();
    #[cfg(windows)]
    {
        let mut c = Command::new("taskkill");
        c.args(["/F", "/T", "/PID", p.as_str()]);
        c.creation_flags(0x0800_0000);
        let _ = c.output();
    }
    #[cfg(not(windows))]
    {
        let _ = Command::new("kill").arg(p).output();
    }
}

fn kill_running() {
    let pid = {
        let mut r = run_state();
        if r.running {
            r.cancelled = true;
        }
        r.pid
    };
    if let Some(pid) = pid {
        kill_tree(pid);
    }
}

/// Cria um comando que não abre janela de console no Windows.
fn new_cmd<S: AsRef<OsStr>>(program: S) -> Command {
    #[allow(unused_mut)]
    let mut c = Command::new(program);
    #[cfg(windows)]
    {
        c.creation_flags(0x0800_0000);
    }
    c
}

fn emit(app: &AppHandle, v: Value) {
    let _ = app.emit("ytdlp-event", v);
}

// ====================================================================
//  Pastas, ferramentas e configurações
// ====================================================================
fn home_dir() -> PathBuf {
    env::var_os("USERPROFILE")
        .or_else(|| env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

fn tools_dir_for(name: &str) -> PathBuf {
    if cfg!(windows) {
        env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(home_dir)
            .join(name)
            .join("tools")
    } else {
        home_dir().join(".local/share").join(name.to_lowercase().replace(' ', "-")).join("tools")
    }
}

/// Pasta do usuário onde as ferramentas são guardadas (não exige administrador).
fn tools_dir() -> PathBuf {
    tools_dir_for(APP_NAME)
}

fn app_dir() -> PathBuf {
    env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."))
}

fn exe_name(name: &str) -> String {
    if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_string()
    }
}

fn which(name: &str) -> Option<PathBuf> {
    let path = env::var_os("PATH")?;
    env::split_paths(&path)
        .map(|d| d.join(exe_name(name)))
        .find(|p| p.is_file())
}

/// Procura um programa: pasta do app, tools/, bin/, pasta do usuário, pasta antiga e PATH.
fn find_tool(name: &str) -> Option<PathBuf> {
    let base = app_dir();
    let dirs = [
        base.clone(),
        base.join("tools"),
        base.join("bin"),
        tools_dir(),
        tools_dir_for("Baixador"),
    ];
    dirs.iter()
        .map(|d| d.join(exe_name(name)))
        .find(|p| p.is_file())
        .or_else(|| which(name))
}

fn config_path() -> PathBuf {
    home_dir().join(".minimalist_ytdlp_gui.json")
}

fn legacy_config_path() -> PathBuf {
    home_dir().join(".baixador_ytdlp.json")
}

fn load_config() -> Value {
    for p in [config_path(), legacy_config_path()] {
        if let Ok(text) = fs::read_to_string(&p) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                if v.is_object() {
                    return v;
                }
            }
        }
    }
    json!({})
}

fn save_config(updates: Value) {
    let mut cfg = load_config();
    if let (Some(obj), Some(upd)) = (cfg.as_object_mut(), updates.as_object()) {
        for (k, v) in upd {
            obj.insert(k.clone(), v.clone());
        }
    }
    let _ = fs::write(config_path(), serde_json::to_string(&cfg).unwrap_or_default());
}

#[derive(Debug, Clone, Deserialize)]
struct Settings {
    folder: String,
    mode: String,
    quality: String,
    #[serde(default)]
    force: bool,
}

fn str_of(v: &Value, key: &str) -> Option<String> {
    v.get(key)
        .and_then(|x| x.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
}

// ====================================================================
//  Comandos chamados pela interface
// ====================================================================
#[tauri::command]
fn init() -> Value {
    let cfg = load_config();
    let folder = str_of(&cfg, "folder")
        .unwrap_or_else(|| home_dir().join("Videos").to_string_lossy().to_string());
    let mode = str_of(&cfg, "mode_v4").unwrap_or_else(|| "video".to_string());
    let quality = str_of(&cfg, "quality_v4")
        .filter(|q| QUALITIES.contains(&q.as_str()))
        .unwrap_or_else(|| "Melhor".to_string());
    let force = cfg.get("force").and_then(|v| v.as_bool()).unwrap_or(false);
    let ytdlp = find_tool("yt-dlp").is_some();
    let ffmpeg = find_tool("ffmpeg").is_some();
    json!({
        "ytdlp": ytdlp,
        "ffmpeg": ffmpeg,
        "folder": folder,
        "mode": mode,
        "quality": quality,
        "qualities": QUALITIES,
        "force": force,
        "frameless": true,
        "needs_setup": !(ytdlp && ffmpeg),
        "can_download": cfg!(windows),
    })
}

#[tauri::command(async)]
fn read_clipboard(app: AppHandle) -> String {
    use tauri_plugin_clipboard_manager::ClipboardExt;
    app.clipboard()
        .read_text()
        .unwrap_or_default()
        .trim()
        .to_string()
}

fn http_client(timeout: Option<Duration>) -> Result<reqwest::blocking::Client, String> {
    reqwest::blocking::Client::builder()
        .user_agent("Mozilla/5.0")
        .connect_timeout(Duration::from_secs(20))
        .timeout(timeout)
        .build()
        .map_err(|e| e.to_string())
}

fn fetch_thumb(url: &str) -> Option<String> {
    let client = http_client(Some(Duration::from_secs(10))).ok()?;
    let resp = client.get(url).send().ok()?.error_for_status().ok()?;
    let ctype = resp
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .map(|s| s.split(';').next().unwrap_or("").trim().to_string())
        .filter(|s| s.starts_with("image/"))
        .unwrap_or_else(|| "image/jpeg".to_string());
    let bytes = resp.bytes().ok()?;
    if bytes.len() > 6_000_000 {
        return None;
    }
    Some(format!("data:{};base64,{}", ctype, STANDARD.encode(&bytes)))
}

#[tauri::command(async)]
fn fetch_info(url: String) -> Value {
    let fail = || json!({ "ok": false });
    let Some(yt) = find_tool("yt-dlp") else { return fail(); };

    let mut cmd = new_cmd(&yt);
    cmd.args(["-J", "--no-playlist", "--flat-playlist", "--no-warnings"])
        .arg(&url)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let Ok(mut child) = cmd.spawn() else { return fail(); };
    let Some(mut out) = child.stdout.take() else { return fail(); };

    let (tx, rx) = mpsc::channel::<Vec<u8>>();
    thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = out.read_to_end(&mut buf);
        let _ = tx.send(buf);
    });
    let buf = match rx.recv_timeout(Duration::from_secs(40)) {
        Ok(b) => {
            let _ = child.wait();
            b
        }
        Err(_) => {
            let _ = child.kill();
            let _ = child.wait();
            return fail();
        }
    };
    let Ok(info) = serde_json::from_slice::<Value>(&buf) else { return fail(); };

    let is_playlist = info.get("_type").and_then(|v| v.as_str()) == Some("playlist");
    let (title, meta, first) = if is_playlist {
        let entries = info
            .get("entries")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let n = info
            .get("playlist_count")
            .and_then(|v| v.as_u64())
            .unwrap_or(entries.len() as u64);
        (
            str_of(&info, "title").unwrap_or_else(|| "Playlist".to_string()),
            format!("Playlist  ·  {n} vídeos"),
            entries.first().cloned().unwrap_or(Value::Null),
        )
    } else {
        let who = str_of(&info, "uploader").or_else(|| str_of(&info, "channel"));
        let dur = info
            .get("duration")
            .and_then(|v| v.as_f64())
            .filter(|d| *d > 0.0)
            .map(|d| fmt_duration(d as u64));
        let meta = [who, dur].into_iter().flatten().collect::<Vec<_>>().join("  ·  ");
        (
            str_of(&info, "title").unwrap_or_else(|| "Sem título".to_string()),
            meta,
            info.clone(),
        )
    };

    let thumb_url = str_of(&info, "thumbnail")
        .or_else(|| str_of(&first, "thumbnail"))
        .or_else(|| {
            [&info, &first].iter().find_map(|v| {
                v.get("thumbnails")
                    .and_then(|t| t.as_array())
                    .and_then(|arr| arr.iter().rev().find_map(|t| str_of(t, "url")))
            })
        });
    // reqwest::blocking não pode rodar dentro do runtime assíncrono do Tauri:
    // por isso a miniatura é buscada numa thread comum.
    let thumb = thumb_url
        .and_then(|u| thread::spawn(move || fetch_thumb(&u)).join().ok().flatten());

    json!({ "ok": true, "title": title, "meta": meta, "thumb": thumb })
}

fn build_command(yt: &Path, url: &str, s: &Settings) -> Vec<String> {
    let out = Path::new(&s.folder).join("%(title)s.%(ext)s");
    let mut cmd: Vec<String> = vec![
        yt.to_string_lossy().to_string(),
        "--newline".into(),
        "--no-colors".into(),
        "--no-playlist".into(),
        "-o".into(),
        out.to_string_lossy().to_string(),
    ];
    if let Some(ff) = find_tool("ffmpeg") {
        if let Some(dir) = ff.parent() {
            cmd.push("--ffmpeg-location".into());
            cmd.push(dir.to_string_lossy().to_string());
        }
    }
    if s.mode == "audio" {
        for a in ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"] {
            cmd.push(a.into());
        }
    } else if s.force {
        // Baixa em MKV e reconverte, assim o ffmpeg sempre recodifica.
        for a in [
            "-f",
            "bv*+ba/b",
            "--merge-output-format",
            "mkv",
            "--recode-video",
            "mp4",
            "--postprocessor-args",
            "VideoConvertor:-c:v libx264 -pix_fmt yuv420p -c:a aac",
        ] {
            cmd.push(a.into());
        }
    } else {
        cmd.push("-f".into());
        cmd.push(build_format(quality_height(&s.quality)));
        cmd.push("--merge-output-format".into());
        cmd.push("mp4".into());
    }
    cmd.push(url.to_string());
    cmd
}

fn run_process(app: AppHandle, cmd: Vec<String>, kind: &'static str) {
    let mut st = ParseState::new();
    let last_error = Arc::new(Mutex::new(String::new()));
    let mut code: i32 = -1;
    let mut err_thread = None;

    let mut c = new_cmd(&cmd[0]);
    c.args(&cmd[1..])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    match c.spawn() {
        Ok(mut child) => {
            run_state().pid = Some(child.id());

            // O yt-dlp escreve os erros no stderr: guardamos a última linha "ERROR".
            if let Some(err) = child.stderr.take() {
                let le = Arc::clone(&last_error);
                err_thread = Some(thread::spawn(move || {
                    let mut rd = BufReader::new(err);
                    let mut buf = Vec::new();
                    loop {
                        buf.clear();
                        match rd.read_until(b'\n', &mut buf) {
                            Ok(0) | Err(_) => break,
                            Ok(_) => {
                                let line = String::from_utf8_lossy(&buf).trim().to_string();
                                if line.starts_with("ERROR") {
                                    if let Ok(mut g) = le.lock() {
                                        *g = line;
                                    }
                                }
                            }
                        }
                    }
                }));
            }

            if let Some(out) = child.stdout.take() {
                let mut rd = BufReader::new(out);
                let mut buf = Vec::new();
                let mut last_emit: Option<Instant> = None;
                loop {
                    buf.clear();
                    match rd.read_until(b'\n', &mut buf) {
                        Ok(0) | Err(_) => break,
                        Ok(_) => {}
                    }
                    let line = String::from_utf8_lossy(&buf).trim_end().to_string();
                    if line.starts_with("ERROR") {
                        if let Ok(mut g) = last_error.lock() {
                            *g = line.clone();
                        }
                    }
                    if kind != "download" {
                        continue;
                    }
                    for ev in parse_line(&line, &mut st) {
                        match ev {
                            Ev::Progress { pct, speed, eta } => {
                                let now = Instant::now();
                                if let Some(t) = last_emit {
                                    if now.duration_since(t) < Duration::from_millis(80) && pct < 99.9 {
                                        continue;
                                    }
                                }
                                last_emit = Some(now);
                                emit(&app, json!({ "t": "progress", "pct": pct, "speed": speed, "eta": eta }));
                            }
                            Ev::Item { i, n } => emit(&app, json!({ "t": "item", "i": i, "n": n })),
                            Ev::Post => emit(&app, json!({ "t": "post" })),
                        }
                    }
                }
            }
            code = child.wait().ok().and_then(|s| s.code()).unwrap_or(-1);
        }
        Err(e) => {
            if let Ok(mut g) = last_error.lock() {
                *g = e.to_string();
            }
        }
    }

    if let Some(h) = err_thread {
        let _ = h.join();
    }
    let cancelled = finish_run();
    let raw = last_error.lock().map(|g| g.clone()).unwrap_or_default();
    let err: String = raw
        .trim_start_matches("ERROR:")
        .trim()
        .chars()
        .take(160)
        .collect();
    emit(
        &app,
        json!({ "t": "done", "kind": kind, "code": code, "cancelled": cancelled, "error": err }),
    );
}

#[tauri::command]
fn start(app: AppHandle, url: String, s: Settings) -> Value {
    let Some(yt) = find_tool("yt-dlp") else {
        return json!({ "ok": false, "error": "yt-dlp não encontrado." });
    };
    let folder = s.folder.trim().to_string();
    if folder.is_empty() {
        return json!({ "ok": false, "error": "Escolha a pasta de destino." });
    }
    if let Err(e) = fs::create_dir_all(&folder) {
        return json!({ "ok": false, "error": format!("Pasta inválida: {e}") });
    }
    save_config(json!({
        "folder": folder, "mode_v4": s.mode, "quality_v4": s.quality, "force": s.force
    }));
    if !begin_run() {
        return json!({ "ok": false, "error": "Já existe uma tarefa em andamento." });
    }
    let cmd = build_command(&yt, &url, &s);
    thread::spawn(move || run_process(app, cmd, "download"));
    json!({ "ok": true })
}

#[tauri::command]
fn cancel() -> bool {
    kill_running();
    true
}

#[tauri::command]
fn update_ytdlp(app: AppHandle) -> Value {
    let Some(yt) = find_tool("yt-dlp") else {
        return json!({ "ok": false });
    };
    if !begin_run() {
        return json!({ "ok": false });
    }
    let cmd = vec![yt.to_string_lossy().to_string(), "-U".to_string()];
    thread::spawn(move || run_process(app, cmd, "update"));
    json!({ "ok": true })
}

#[tauri::command]
fn save_settings(s: Settings) -> bool {
    save_config(json!({
        "folder": s.folder, "mode_v4": s.mode, "quality_v4": s.quality, "force": s.force
    }));
    true
}

#[tauri::command(async)]
fn choose_folder(app: AppHandle, current: String) -> Option<String> {
    use tauri_plugin_dialog::DialogExt;
    let mut dlg = app.dialog().file();
    if !current.is_empty() && Path::new(&current).is_dir() {
        dlg = dlg.set_directory(&current);
    }
    dlg.blocking_pick_folder()
        .and_then(|p| p.into_path().ok())
        .map(|p| p.to_string_lossy().to_string())
}

#[tauri::command]
fn open_folder(folder: String) -> bool {
    #[cfg(windows)]
    let folder = folder.replace('/', "\\");
    if folder.is_empty() || !Path::new(&folder).is_dir() {
        return false;
    }
    #[cfg(windows)]
    let prog = "explorer";
    #[cfg(target_os = "macos")]
    let prog = "open";
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let prog = "xdg-open";
    Command::new(prog).arg(&folder).spawn().is_ok()
}

#[tauri::command]
fn minimize(window: tauri::Window) {
    let _ = window.minimize();
}

#[tauri::command]
fn close_app(window: tauri::Window) {
    kill_running();
    let _ = window.close();
}

// ====================================================================
//  Instalação automática das ferramentas (primeiro uso, sem admin)
// ====================================================================
enum SetupError {
    Cancelled,
    Failed(String),
}

type SResult<T> = Result<T, SetupError>;

fn fail<E: ToString>(e: E) -> SetupError {
    SetupError::Failed(e.to_string())
}

type Report<'a> = &'a mut dyn FnMut(f64, String, String);

fn download_file(url: &str, dest: &Path, report: Report) -> SResult<()> {
    let tmp = PathBuf::from(format!("{}.part", dest.display()));
    let result = (|| -> SResult<()> {
        let client = http_client(None).map_err(fail)?;
        let mut resp = client
            .get(url)
            .send()
            .and_then(|r| r.error_for_status())
            .map_err(fail)?;
        let total = resp.content_length().unwrap_or(0);
        let mut out = File::create(&tmp).map_err(fail)?;
        let mut buf = vec![0u8; 256 * 1024];
        let mut got: u64 = 0;
        let t0 = Instant::now();
        loop {
            if is_cancelled() {
                return Err(SetupError::Cancelled);
            }
            let n = resp.read(&mut buf).map_err(fail)?;
            if n == 0 {
                break;
            }
            out.write_all(&buf[..n]).map_err(fail)?;
            got += n as u64;
            let bps = got as f64 / t0.elapsed().as_secs_f64().max(0.001);
            let frac = if total > 0 { (got as f64 / total as f64).min(1.0) } else { 0.0 };
            let eta = if total > 0 && bps > 0.0 {
                fmt_eta((total - got.min(total)) as f64 / bps)
            } else {
                String::new()
            };
            report(frac, fmt_speed(bps), eta);
        }
        drop(out);
        fs::rename(&tmp, dest).map_err(fail)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    result
}

fn fetch_text(url: &str) -> Result<String, String> {
    let client = http_client(Some(Duration::from_secs(20)))?;
    client
        .get(url)
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.text())
        .map_err(|e| e.to_string())
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| e.to_string())?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

fn install_ytdlp(dir: &Path, report: Report) -> SResult<()> {
    let dest = dir.join("yt-dlp.exe");
    download_file(YTDLP_URL, &dest, report)?;

    // Verificação de integridade (se a lista de hashes estiver disponível).
    let expected = fetch_text(YTDLP_SUMS_URL).ok().and_then(|text| {
        text.lines().find_map(|line| {
            let parts: Vec<&str> = line.split_whitespace().collect();
            if parts.len() >= 2 && parts[parts.len() - 1].trim_start_matches('*') == "yt-dlp.exe" {
                Some(parts[0].to_lowercase())
            } else {
                None
            }
        })
    });
    if let Some(exp) = expected {
        if sha256_file(&dest).map_err(fail)? != exp {
            let _ = fs::remove_file(&dest);
            return Err(SetupError::Failed(
                "Falha na verificação de integridade do yt-dlp.".to_string(),
            ));
        }
    }
    Ok(())
}

fn extract_ffmpeg(zpath: &Path, dir: &Path) -> SResult<()> {
    let file = File::open(zpath).map_err(fail)?;
    let mut archive = zip::ZipArchive::new(file).map_err(fail)?;

    let mut found: Vec<(String, String)> = Vec::new(); // (ferramenta, nome dentro do zip)
    for i in 0..archive.len() {
        let name = match archive.by_index(i) {
            Ok(f) => f.name().to_string(),
            Err(_) => continue,
        };
        let low = name.to_lowercase();
        for tool in ["ffmpeg.exe", "ffprobe.exe"] {
            if low.ends_with(&format!("/bin/{tool}")) {
                found.push((tool.to_string(), name.clone()));
            }
        }
    }
    if !found.iter().any(|(t, _)| t == "ffmpeg.exe") {
        return Err(SetupError::Failed("ffmpeg.exe não encontrado no pacote.".to_string()));
    }
    for (tool, name) in found {
        let mut entry = archive.by_name(&name).map_err(fail)?;
        let mut out = File::create(dir.join(&tool)).map_err(fail)?;
        std::io::copy(&mut entry, &mut out).map_err(fail)?;
    }
    Ok(())
}

fn install_ffmpeg(dir: &Path, report: Report, on_extract: &dyn Fn()) -> SResult<()> {
    let zpath = dir.join("ffmpeg-download.zip");
    let mut last = String::from("erro desconhecido");
    for url in FFMPEG_ZIPS {
        let attempt = (|| -> SResult<()> {
            download_file(url, &zpath, &mut *report)?;
            on_extract();
            extract_ffmpeg(&zpath, dir)
        })();
        let _ = fs::remove_file(&zpath);
        match attempt {
            Ok(()) => return Ok(()),
            Err(SetupError::Cancelled) => return Err(SetupError::Cancelled),
            Err(SetupError::Failed(e)) => last = e,
        }
    }
    Err(SetupError::Failed(format!("Não foi possível baixar o ffmpeg ({last})")))
}

fn run_setup(app: AppHandle) {
    let dir = tools_dir();
    let result = (|| -> SResult<()> {
        fs::create_dir_all(&dir).map_err(fail)?;
        let need_y = find_tool("yt-dlp").is_none();
        let need_f = find_tool("ffmpeg").is_none();
        let both = need_y && need_f;
        // Parte da barra reservada a cada etapa: (início, tamanho) em %.
        let y_span = (0.0_f64, if both { 10.0_f64 } else { 100.0 });
        let f_span = (if both { 10.0_f64 } else { 0.0 }, if both { 90.0_f64 } else { 100.0 });

        if need_y {
            let a = app.clone();
            let mut last: Option<Instant> = None;
            let mut rep = move |frac: f64, speed: String, eta: String| {
                let now = Instant::now();
                if let Some(t) = last {
                    if now.duration_since(t) < Duration::from_millis(100) && frac < 1.0 {
                        return;
                    }
                }
                last = Some(now);
                emit(
                    &a,
                    json!({
                        "t": "progress", "pct": y_span.0 + y_span.1 * frac,
                        "speed": speed, "eta": eta, "label": "Baixando yt-dlp"
                    }),
                );
            };
            install_ytdlp(&dir, &mut rep)?;
        }
        if need_f {
            let a = app.clone();
            let mut last: Option<Instant> = None;
            let mut rep = move |frac: f64, speed: String, eta: String| {
                let now = Instant::now();
                if let Some(t) = last {
                    if now.duration_since(t) < Duration::from_millis(100) && frac < 1.0 {
                        return;
                    }
                }
                last = Some(now);
                emit(
                    &a,
                    json!({
                        "t": "progress", "pct": f_span.0 + f_span.1 * frac,
                        "speed": speed, "eta": eta, "label": "Baixando ffmpeg"
                    }),
                );
            };
            let a2 = app.clone();
            let end = f_span.0 + f_span.1;
            install_ffmpeg(&dir, &mut rep, &|| {
                emit(
                    &a2,
                    json!({
                        "t": "progress", "pct": end, "speed": "", "eta": "",
                        "label": "Extraindo ffmpeg…"
                    }),
                )
            })?;
        }
        Ok(())
    })();

    let cancelled = finish_run();
    let (code, err) = match result {
        Ok(()) | Err(SetupError::Cancelled) => (0, String::new()),
        Err(SetupError::Failed(e)) => (1, e.chars().take(160).collect::<String>()),
    };
    emit(
        &app,
        json!({ "t": "done", "kind": "setup", "code": code, "cancelled": cancelled, "error": err }),
    );
}

#[tauri::command]
fn setup(app: AppHandle) -> Value {
    if !cfg!(windows) {
        return json!({ "ok": false, "error": "Instale yt-dlp e ffmpeg manualmente neste sistema." });
    }
    if !begin_run() {
        return json!({ "ok": false, "error": "Já existe uma tarefa em andamento." });
    }
    thread::spawn(move || run_setup(app));
    json!({ "ok": true })
}

// ====================================================================
//  Inicialização
// ====================================================================
#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .on_window_event(|_window, event| {
            if let tauri::WindowEvent::CloseRequested { .. } = event {
                kill_running();
            }
        })
        .invoke_handler(tauri::generate_handler![
            init,
            read_clipboard,
            fetch_info,
            start,
            cancel,
            setup,
            update_ytdlp,
            save_settings,
            choose_folder,
            open_folder,
            minimize,
            close_app
        ])
        .run(tauri::generate_context!())
        .expect("erro ao iniciar o aplicativo");
}
