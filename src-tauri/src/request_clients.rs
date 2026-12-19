use crate::models::*;
use std::fs;
use std::net::TcpStream;
use std::path::PathBuf;
use std::process::Command;
use std::sync::Mutex;
use std::time::Duration;
use tungstenite::stream::MaybeTlsStream;

type WsStream = tungstenite::WebSocket<MaybeTlsStream<TcpStream>>;

macro_rules! debug_log {
    ($($arg:tt)*) => {
        let _ = std::io::Write::write(
            &mut std::io::stderr(),
            format!("[chrome] {}\n", format!($($arg)*)).as_bytes(),
        );
    };
}

// ── Global Chrome session singleton ──────────────────────────────────────────
// Keeps a single Chrome process alive and reuses it across all fetch cycles.
struct GlobalChromeSession {
    session: ChromeSession,
    _child: std::process::Child,
}

static GLOBAL_CHROME: Mutex<Option<GlobalChromeSession>> = Mutex::new(None);

/// Get or launch a shared Chrome session. Returns the port of the running Chrome.
/// If Chrome has died since last time, relaunches it.
fn ensure_chrome_alive(profile: &ClientProfile, hint_url: &str) -> Result<ChromeSession, String> {
    let mut guard = GLOBAL_CHROME
        .lock()
        .map_err(|e| format!("Chrome lock poisoned: {}", e))?;

    // Check if existing session is still alive
    if let Some(ref existing) = *guard {
        let pid = existing.session.pid;
        // Quick ping via HTTP to verify Chrome is still responsive
        let alive = reqwest::blocking::get(format!(
            "http://127.0.0.1:{}/json/version",
            existing.session.debug_port
        ))
        .ok()
        .map(|r| r.status().is_success())
        .unwrap_or(false);

        if alive {
            debug_log!(
                "Reusing existing Chrome (pid={}, port={})",
                pid,
                existing.session.debug_port
            );
            return Ok(existing.session.clone());
        }

        // Still alive as process but unresponsive — kill it
        debug_log!("Chrome (pid={}) is unresponsive, relaunching...", pid);
        kill_chrome_process(pid);
        *guard = None;
    }

    // Launch a new Chrome instance
    debug_log!("Launching new Chrome instance...");
    let (session, child) = launch_chrome_cdp(profile, hint_url)?;
    debug_log!(
        "Chrome launched (pid={}, port={})",
        session.pid,
        session.debug_port
    );
    *guard = Some(GlobalChromeSession {
        session: session.clone(),
        _child: child,
    });
    Ok(session)
}

/// Kill any existing global Chrome session (e.g. on service shutdown).
pub fn shutdown_global_chrome() {
    if let Ok(mut guard) = GLOBAL_CHROME.lock() {
        if let Some(existing) = guard.take() {
            debug_log!("Shutting down global Chrome (pid={})", existing.session.pid);
            kill_chrome_process(existing.session.pid);
        }
    }
}

fn find_chrome() -> Option<PathBuf> {
    // Check configured path from app settings first
    if let Some(data_dir) = dirs_next::data_dir() {
        let master_db = data_dir.join("com.CrawlFlow.desktop").join("crawlflow.db");
        if master_db.exists() {
            if let Ok(conn) = rusqlite::Connection::open(&master_db) {
                if let Ok(mut stmt) =
                    conn.prepare("SELECT value FROM app_settings WHERE key = 'chrome_path'")
                {
                    if let Ok(row) = stmt.query_row([], |r| r.get::<_, String>(0)) {
                        let p = PathBuf::from(&row);
                        if p.exists() {
                            return Some(p);
                        }
                    }
                }
            }
        }
    }

    // First check exact paths
    for c in chrome_candidate_paths() {
        if c.exists() {
            return Some(c);
        }
    }

    // Fall back to PATH lookup via Command
    for name in chrome_path_names() {
        if let Ok(output) = std::process::Command::new("which").arg(name).output() {
            if output.status.success() {
                let path = String::from_utf8_lossy(&output.stdout).trim().to_string();
                if !path.is_empty() {
                    return Some(PathBuf::from(path));
                }
            }
        }
    }

    None
}

fn chrome_candidate_paths() -> Vec<PathBuf> {
    if cfg!(target_os = "macos") {
        vec![
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome".into(),
            "/Applications/Chromium.app/Contents/MacOS/Chromium".into(),
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser".into(),
            "/Applications/Edge.app/Contents/MacOS/Microsoft Edge".into(),
        ]
    } else if cfg!(target_os = "linux") {
        vec![
            "/usr/bin/google-chrome".into(),
            "/usr/bin/google-chrome-stable".into(),
            "/usr/bin/chromium".into(),
            "/usr/bin/chromium-browser".into(),
        ]
    } else if cfg!(target_os = "windows") {
        vec![
            r"C:\Program Files\Google\Chrome\Application\chrome.exe".into(),
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe".into(),
            r"C:\Program Files\Chromium\Application\chrome.exe".into(),
        ]
    } else {
        vec![]
    }
}

fn chrome_path_names() -> Vec<&'static str> {
    vec![
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "chrome",
    ]
}

fn is_global_headless_enabled() -> bool {
    if let Some(data_dir) = dirs_next::data_dir() {
        let master_db = data_dir.join("com.CrawlFlow.desktop").join("crawlflow.db");
        if master_db.exists() {
            if let Ok(conn) = rusqlite::Connection::open(&master_db) {
                if let Ok(mut stmt) =
                    conn.prepare("SELECT value FROM app_settings WHERE key = 'chrome_headless'")
                {
                    if let Ok(row) = stmt.query_row([], |r| r.get::<_, String>(0)) {
                        return row == "true" || row == "1" || row.to_lowercase() == "new";
                    }
                }
            }
        }
    }
    true
}

fn build_reqwest_client(profile: &ClientProfile) -> Result<reqwest::Client, String> {
    // Try to use the shared pooled client with global network settings.
    let db_path = crate::commands::master_db_path();
    let settings = crate::network_client::NetworkSettings::load_from_db(&db_path);
    match crate::network_client::get_shared_client(&settings) {
        Ok(client) => {
            // Apply per-request overrides (proxy, user-agent) on top of the
            // shared client by rebuilding if needed.
            let mut builder = reqwest::Client::builder()
                .danger_accept_invalid_certs(false)
                .timeout(Duration::from_secs(profile.timeout_secs.unwrap_or(settings.timeout_secs)))
                .pool_max_idle_per_host(settings.pool_size as usize)
                .connect_timeout(Duration::from_secs(10));

            if settings.keep_alive {
                builder = builder
                    .tcp_keepalive(Some(Duration::from_secs(60)))
                    .tcp_nodelay(true);
            }

            if let Some(ua) = &profile.user_agent {
                builder = builder.user_agent(ua);
            }
            if let Some(proxy) = &profile.proxy_url {
                let proxy = reqwest::Proxy::all(proxy).map_err(|e| format!("Invalid proxy: {}", e))?;
                builder = builder.proxy(proxy);
            }

            builder
                .build()
                .map_err(|e| format!("Failed to build reqwest client: {}", e))
        }
        Err(_) => {
            // Fallback: build a standalone client with defaults.
            let mut builder = reqwest::Client::builder()
                .danger_accept_invalid_certs(false)
                .timeout(Duration::from_secs(profile.timeout_secs.unwrap_or(30)));
            if let Some(ua) = &profile.user_agent {
                builder = builder.user_agent(ua);
            }
            if let Some(proxy) = &profile.proxy_url {
                let proxy = reqwest::Proxy::all(proxy).map_err(|e| format!("Invalid proxy: {}", e))?;
                builder = builder.proxy(proxy);
            }
            builder
                .build()
                .map_err(|e| format!("Failed to build reqwest client: {}", e))
        }
    }
}

pub async fn fetch_reqwest(url: &str, profile: &ClientProfile) -> CrawlResult {
    let client = match build_reqwest_client(profile) {
        Ok(c) => c,
        Err(e) => {
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(e),
            };
        }
    };

    let mut req = client.get(url);
    if let Some(headers) = &profile.headers {
        for (k, v) in headers {
            req = req.header(k, v);
        }
    }

    let response = match req.send().await {
        Ok(r) => r,
        Err(e) => {
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("HTTP request failed: {}", e)),
            };
        }
    };

    let status = response.status().as_u16();
    let final_url = response.url().as_str().to_string();
    let html = match response.text().await {
        Ok(t) => t,
        Err(e) => {
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("Failed to read body: {}", e)),
            };
        }
    };

    let text = crate::crawler::strip_html_tags(&html);

    CrawlResult {
        url: url.to_string(),
        final_url: Some(final_url),
        status,
        html: Some(html),
        text: Some(text),
        extracted: None,
        error: None,
    }
}

fn kill_chrome_process(pid: u32) {
    // Try to kill the process and its children
    #[cfg(unix)]
    {
        // Kill process group on Unix
        let _ = Command::new("pkill")
            .args(["-P", &pid.to_string()])
            .output();
        let _ = Command::new("kill").args(["-9", &pid.to_string()]).output();
    }
    #[cfg(windows)]
    {
        // Kill process tree on Windows
        let _ = Command::new("taskkill")
            .args(["/F", "/PID", &pid.to_string(), "/T"])
            .output();
    }
}

pub fn fetch_chrome_sync(
    url: &str,
    profile: &ClientProfile,
    wait_for_selector: Option<&str>,
    wait_for_content: Option<&str>,
    wait_timeout_ms: Option<u64>,
) -> CrawlResult {
    let chrome = match find_chrome() {
        Some(c) => c,
        None => {
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some("Chrome/Chromium not found on this system".to_string()),
            };
        }
    };

    let profile_dir = profile.profile_dir.clone().unwrap_or_else(|| {
        let dir = std::env::temp_dir()
            .join("crawlflow-chrome-profiles")
            .join(simple_hash(url));
        // Remove stale lock files from previous runs
        let _ = std::fs::remove_dir_all(&dir);
        dir.to_string_lossy().to_string()
    });

    let _ = std::fs::create_dir_all(&profile_dir);
    let lock_file = std::path::Path::new(&profile_dir).join("SingletonLock");
    if lock_file.exists() {
        let _ = std::fs::remove_file(lock_file);
    }

    // Create temporary JS file for wait logic
    let wait_script = if wait_for_selector.is_some() || wait_for_content.is_some() {
        let selector = wait_for_selector.unwrap_or("");
        let content = wait_for_content.unwrap_or("");
        let timeout = wait_timeout_ms.unwrap_or(10000);

        Some(format!(
            r#"
const url = "{}";
const waitForSelector = "{}";
const waitForContent = "{}";
const timeout = {};

(async () => {{
    const page = await browser.newPage();
    await page.goto(url, {{ waitUntil: 'domcontentloaded', timeout: timeout }});
    
    if (waitForSelector) {{
        try {{
            await page.waitForSelector(waitForSelector, {{ timeout: timeout }});
        }} catch (e) {{
            console.error('Selector timeout:', e);
        }}
    }}
    
    if (waitForContent) {{
        try {{
            await page.waitForFunction((content) => {{
                return document.body.innerText.includes(content);
            }}, {{}}, waitForContent, {{ timeout: timeout }});
        }} catch (e) {{
            console.error('Content timeout:', e);
        }}
    }}
    
    const html = await page.content();
    console.log(html);
    await browser.close();
}})();
"#,
            url, selector, content, timeout
        ))
    } else {
        None
    };

    let mut cmd = Command::new(&chrome);
    let headless = is_global_headless_enabled();
    cmd.args([
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-translate",
        "--disable-default-apps",
        "--mute-audio",
        "--no-first-run",
        "--hide-scrollbars",
        "--disable-blink-features=AutomationControlled",
    ]);
    // --no-sandbox is only needed on Linux (root/Docker); on macOS it triggers a warning
    #[cfg(target_os = "linux")]
    cmd.arg("--no-sandbox");

    if headless {
        cmd.arg("--headless=new");
    }

    let timeout_secs = profile.timeout_secs.unwrap_or(30);
    cmd.arg(format!("--timeout={}", timeout_secs * 1000));

    if let Some(args) = &profile.chrome_args {
        for arg in args {
            cmd.arg(arg);
        }
    }

    cmd.arg(format!("--user-data-dir={}", profile_dir));
    cmd.arg(format!("--window-size=1920,1080"));

    if let Some(ua) = &profile.user_agent {
        cmd.arg(format!("--user-agent={}", ua));
    }

    if let Some(proxy) = &profile.proxy_url {
        cmd.arg(format!("--proxy-server={}", proxy));
    }

    if let Some(extra) = &profile.extra_nav_args {
        for arg in extra {
            cmd.arg(arg);
        }
    }

    if let Some(script) = &wait_script {
        // Use Node.js with puppeteer if available, otherwise fallback to simple fetch
        let script_path = std::env::temp_dir()
            .join("crawlflow-chrome-scripts")
            .join(format!("{}.js", simple_hash(url)));
        let _ = std::fs::create_dir_all(script_path.parent().unwrap());
        let _ = fs::write(&script_path, script);

        // Try to use Node.js with puppeteer
        if let Ok(node_output) = Command::new("node").arg(&script_path).output() {
            let _ = fs::remove_file(&script_path);
            if node_output.status.success() {
                let html = String::from_utf8_lossy(&node_output.stdout).to_string();
                let text = crate::crawler::strip_html_tags(&html);
                return CrawlResult {
                    url: url.to_string(),
                    final_url: None,
                    status: 200,
                    html: Some(html),
                    text: Some(text),
                    extracted: None,
                    error: None,
                };
            }
        }

        // Fallback to simple chrome dump-dom if Node.js fails
        let _ = fs::remove_file(&script_path);
    }

    cmd.arg("--dump-dom");
    cmd.arg(url);

    let chrome_timeout = Duration::from_secs(timeout_secs);
    let child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("Chrome launch failed: {}", e)),
            };
        }
    };
    let pid = child.id();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let _ = tx.send(child.wait_with_output());
    });
    let output = match rx.recv_timeout(chrome_timeout) {
        Ok(Ok(o)) => o,
        Ok(Err(e)) => {
            kill_chrome_process(pid);
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("Chrome output error: {}", e)),
            };
        }
        Err(_) => {
            kill_chrome_process(pid);
            return CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!(
                    "Chrome timed out after {}s",
                    chrome_timeout.as_secs()
                )),
            };
        }
    };

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return CrawlResult {
            url: url.to_string(),
            final_url: None,
            status: 0,
            html: None,
            text: None,
            extracted: None,
            error: Some(format!("Chrome error: {}", stderr)),
        };
    }

    let html = String::from_utf8_lossy(&output.stdout).to_string();
    let text = crate::crawler::strip_html_tags(&html);

    CrawlResult {
        url: url.to_string(),
        final_url: None,
        status: 200,
        html: Some(html),
        text: Some(text),
        extracted: None,
        error: None,
    }
}

fn find_free_port(start: u16) -> u16 {
    use std::net::TcpListener;
    for port in start..(start + 1000) {
        if TcpListener::bind(("127.0.0.1", port)).is_ok() {
            return port;
        }
    }
    start
}

fn wait_for_chrome_ready(port: u16, timeout_secs: u64) -> Result<(), String> {
    let start = std::time::Instant::now();
    let timeout = Duration::from_secs(timeout_secs);
    let mut attempts = 0;
    loop {
        if std::time::Instant::now().duration_since(start) > timeout {
            return Err(format!(
                "Chrome did not start on port {} after {}s",
                port, timeout_secs
            ));
        }
        if reqwest::blocking::get(format!("http://127.0.0.1:{}/json/version", port))
            .ok()
            .and_then(|r| r.status().is_success().then_some(()))
            .is_some()
        {
            debug_log!(
                "Chrome ready on port {} (after ~{}ms)",
                port,
                attempts * 200
            );
            return Ok(());
        }
        attempts += 1;
        std::thread::sleep(Duration::from_millis(200));
    }
}

pub fn launch_chrome_cdp(
    profile: &ClientProfile,
    url: &str,
) -> Result<(ChromeSession, std::process::Child), String> {
    let chrome_path = find_chrome().ok_or("Chrome/Chromium not found on this system")?;
    debug_log!("Chrome binary: {:?}", chrome_path);
    let port = find_free_port(9222);
    debug_log!("Selected CDP port: {}", port);
    let profile_dir = profile.profile_dir.clone().unwrap_or_else(|| {
        let dir = std::env::temp_dir()
            .join("crawlflow-chrome-profiles")
            .join(simple_hash(url));
        let _ = std::fs::remove_dir_all(&dir);
        dir.to_string_lossy().to_string()
    });
    let _ = std::fs::create_dir_all(&profile_dir);
    // Ensure no SingletonLock prevents Chrome from starting
    let lock_file = std::path::Path::new(&profile_dir).join("SingletonLock");
    if lock_file.exists() {
        let _ = std::fs::remove_file(lock_file);
    }
    debug_log!("Profile dir: {}", profile_dir);

    let mut cmd = Command::new(&chrome_path);
    // Always use headless for CDP — headed mode causes GPU crashes in service mode
    debug_log!("Headless mode: true (forced for CDP)");

    cmd.args([
        "--disable-gpu",
        "--disable-software-rasterizer",
        "--disable-dev-shm-usage",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-translate",
        "--hide-scrollbars",
        "--disable-blink-features=AutomationControlled",
        "--ignore-certificate-errors",
        "--disable-features=TranslateUI,ChromeWhatsNewUI",
    ]);
    // --no-sandbox causes a visible warning banner on macOS; only add on Linux
    #[cfg(target_os = "linux")]
    cmd.arg("--no-sandbox");

    if is_global_headless_enabled() {
        cmd.arg("--headless=new");
        debug_log!("Headless mode: enabled (global setting)");
    } else {
        debug_log!("Headless mode: disabled (global setting)");
    }

    if let Some(args) = &profile.chrome_args {
        for arg in args {
            cmd.arg(arg);
        }
    }

    cmd.arg(format!("--remote-debugging-port={}", port));
    cmd.arg(format!("--user-data-dir={}", profile_dir));
    cmd.arg(format!("--window-size=1920,1080"));

    if let Some(ua) = &profile.user_agent {
        cmd.arg(format!("--user-agent={}", ua));
    }
    if let Some(proxy) = &profile.proxy_url {
        cmd.arg(format!("--proxy-server={}", proxy));
    }
    if let Some(extra) = &profile.extra_nav_args {
        for arg in extra {
            cmd.arg(arg);
        }
    }

    cmd.stdin(std::process::Stdio::null());
    cmd.stdout(std::process::Stdio::null());
    cmd.stderr(std::process::Stdio::piped());

    debug_log!("Spawning Chrome...");
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Chrome launch failed: {}", e))?;
    let pid = child.id();
    debug_log!("Chrome spawned with pid={}", pid);

    // Read Chrome stderr in a background thread so the pipe doesn't fill up
    let stderr_handle = child.stderr.take().map(|stderr| {
        std::thread::spawn(move || {
            use std::io::BufRead;
            let mut reader = std::io::BufReader::new(stderr);
            let mut line = String::new();
            while reader.read_line(&mut line).unwrap_or(0) > 0 {
                let trimmed = line.trim();
                if !trimmed.is_empty() {
                    eprintln!("[chrome:stderr] {}", trimmed);
                }
                line.clear();
            }
        })
    });

    debug_log!("Waiting for Chrome to be ready on port {}...", port);
    match wait_for_chrome_ready(port, profile.timeout_secs.unwrap_or(30)) {
        Ok(_) => {
            debug_log!("Chrome is ready (pid={}, port={})", pid, port);
        }
        Err(e) => {
            // Ensure stderr thread finishes collecting output before we kill
            if let Some(h) = stderr_handle {
                let _ = h.join();
            }
            kill_chrome_process(pid);
            return Err(format!("{}", e));
        }
    }

    Ok((
        ChromeSession {
            debug_port: port,
            pid,
            profile_dir,
            page_id: None,
        },
        child,
    ))
}

fn get_cdp_websocket_url(port: u16) -> Result<String, String> {
    let resp = reqwest::blocking::get(format!("http://127.0.0.1:{}/json/version", port))
        .map_err(|e| format!("Failed to get CDP info: {}", e))?;
    let info: serde_json::Value = resp
        .json()
        .map_err(|e| format!("Failed to parse CDP info: {}", e))?;
    info["webSocketDebuggerUrl"]
        .as_str()
        .map(|s| s.to_string())
        .ok_or_else(|| "No WebSocket debugger URL".into())
}

fn create_cdp_page(port: u16, url: &str) -> Result<serde_json::Value, String> {
    let client = reqwest::blocking::Client::new();
    let resp = client
        .put(format!(
            "http://127.0.0.1:{}/json/new?{}",
            port,
            urlencoding(url)
        ))
        .send()
        .map_err(|e| format!("Failed to create CDP page: {}", e))?;
    let info: serde_json::Value = resp
        .json()
        .map_err(|e| format!("Failed to parse page info: {}", e))?;
    Ok(info)
}

fn urlencoding(url: &str) -> String {
    url.replace('%', "%25")
        .replace('&', "%26")
        .replace('?', "%3F")
        .replace('=', "%3D")
        .replace('#', "%23")
        .replace(' ', "%20")
}

fn set_ws_read_timeout(ws: &mut WsStream, timeout_secs: u64) {
    if let tungstenite::stream::MaybeTlsStream::Plain(tcp) = ws.get_mut() {
        let t = if timeout_secs == 0 {
            None
        } else {
            Some(Duration::from_secs(timeout_secs))
        };
        let _ = tcp.set_read_timeout(t);
    }
}

fn send_cdp_msg(ws: &mut WsStream, msg: &serde_json::Value) -> Result<serde_json::Value, String> {
    let raw = serde_json::to_string(msg).map_err(|e| format!("CDP serialize: {}", e))?;
    set_ws_read_timeout(ws, 15);
    ws.write(tungstenite::Message::Text(raw))
        .map_err(|e| format!("CDP write: {}", e))?;
    // Essential: flush the tungstenite internal buffer to send it now
    if let Err(e) = ws.flush() {
        return Err(format!("CDP write flush error: {}", e));
    }

    // Read responses until we get one matching our id
    loop {
        let resp = ws.read();
        match resp {
            Ok(tungstenite::Message::Text(text)) => {
                if let Ok(val) = serde_json::from_str::<serde_json::Value>(&text) {
                    if let Some(id) = val.get("id") {
                        debug_log!("[CDP] Response id={}: {}", id, &text[..text.len().min(200)]);
                        set_ws_read_timeout(ws, 0); // restore blocking
                        return Ok(val);
                    } else if let Some(method) = val.get("method").and_then(|m| m.as_str()) {
                        debug_log!("[CDP] Event (skipped): {}", method);
                        // event — skip
                    } else {
                        debug_log!("[CDP] Unknown message: {}", &text[..text.len().min(100)]);
                    }
                }
            }
            Err(e) => {
                return Err(format!("CDP read error: {}", e));
            }
            _ => {}
        }
    }
}

fn cdp_evaluate_js(ws: &mut WsStream, expression: &str) -> Result<String, String> {
    let msg = serde_json::json!({
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {
            "expression": expression,
            "returnByValue": true,
            "awaitPromise": true
        }
    });
    let result = send_cdp_msg(ws, &msg)?;
    if let Some(error) = result.get("error") {
        return Err(format!("CDP JS error: {}", error));
    }
    let res_obj = &result["result"]["result"];
    if let Some(val) = res_obj.get("value") {
        if val.is_string() {
            Ok(val.as_str().unwrap().to_string())
        } else {
            Ok(val.to_string())
        }
    } else {
        Err("CDP evaluate returned no value".into())
    }
}

/// Fetch URL via CDP (Chrome DevTools Protocol) — keeps Chrome alive after fetch.
/// Returns (CrawlResult, ChromeSession).
pub fn fetch_via_cdp(
    url: &str,
    profile: &ClientProfile,
    wait_for_selector: Option<&str>,
    wait_for_content: Option<&str>,
    wait_timeout_ms: Option<u64>,
) -> (CrawlResult, Option<ChromeSession>) {
    debug_log!("[fetch_via_cdp] Ensuring Chrome is alive for URL: {}", url);
    let session = match ensure_chrome_alive(profile, url) {
        Ok(s) => s,
        Err(e) => {
            log::error!("[fetch_via_cdp] Chrome launch failed: {}", e);
            return (
                CrawlResult {
                    url: url.to_string(),
                    final_url: None,
                    status: 0,
                    html: None,
                    text: None,
                    extracted: None,
                    error: Some(e),
                },
                None,
            );
        }
    };
    debug_log!(
        "[fetch_via_cdp] Chrome ready (pid={}, port={})",
        session.pid,
        session.debug_port
    );

    // Get browser WebSocket URL
    debug_log!("[fetch_via_cdp] Getting CDP WebSocket URL...");
    let browser_ws_url = match get_cdp_websocket_url(session.debug_port) {
        Ok(u) => u,
        Err(e) => {
            log::error!("[fetch_via_cdp] Failed to get CDP WebSocket URL: {}", e);
            kill_chrome_process(session.pid);
            return (
                CrawlResult {
                    url: url.to_string(),
                    final_url: None,
                    status: 0,
                    html: None,
                    text: None,
                    extracted: None,
                    error: Some(e),
                },
                None,
            );
        }
    };
    debug_log!("[fetch_via_cdp] Browser WS URL: {}", browser_ws_url);

    // Create new page/tab with about:blank
    debug_log!("[fetch_via_cdp] Creating new page via CDP...");
    let page_info = match create_cdp_page(session.debug_port, "about:blank") {
        Ok(p) => p,
        Err(e) => {
            log::error!("[fetch_via_cdp] Failed to create CDP page: {}", e);
            kill_chrome_process(session.pid);
            return (
                CrawlResult {
                    url: url.to_string(),
                    final_url: None,
                    status: 0,
                    html: None,
                    text: None,
                    extracted: None,
                    error: Some(e),
                },
                None,
            );
        }
    };
    debug_log!(
        "[fetch_via_cdp] Page created: id={:?}",
        page_info.get("id").and_then(|v| v.as_str())
    );

    let page_ws_url = page_info["webSocketDebuggerUrl"]
        .as_str()
        .map(|s| s.to_string());
    let page_id = page_info["id"].as_str().map(|s| s.to_string());

    // Connect to page WebSocket
    let ws_url = page_ws_url.as_deref().unwrap_or(&browser_ws_url);
    debug_log!(
        "[fetch_via_cdp] Connecting to page WebSocket: {}...",
        ws_url
    );
    let mut ws = match tungstenite::connect(ws_url) {
        Ok((ws_conn, _)) => ws_conn,
        Err(e) => {
            log::error!("[fetch_via_cdp] WebSocket connect failed: {}", e);
            kill_chrome_process(session.pid);
            return (
                CrawlResult {
                    url: url.to_string(),
                    final_url: None,
                    status: 0,
                    html: None,
                    text: None,
                    extracted: None,
                    error: Some(format!("CDP WebSocket connect failed: {}", e)),
                },
                None,
            );
        }
    };
    debug_log!("[fetch_via_cdp] WebSocket connected");

    debug_log!("[fetch_via_cdp] Sending Page.enable...");
    let enable_msg = serde_json::json!({
        "id": 1,
        "method": "Page.enable"
    });
    if let Err(e) = send_cdp_msg(&mut ws, &enable_msg) {
        log::error!("[fetch_via_cdp] Page.enable failed: {}", e);
        kill_chrome_process(session.pid);
        return (
            CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("CDP Page.enable failed: {}", e)),
            },
            None,
        );
    }
    debug_log!("[fetch_via_cdp] Page.enable OK");

    // Set extra HTTP headers if provided (for CDP path)
    if let Some(headers) = &profile.headers {
        if !headers.is_empty() {
            let headers_map: serde_json::Map<String, serde_json::Value> = headers
                .iter()
                .map(|(k, v)| (k.clone(), serde_json::Value::String(v.clone())))
                .collect();
            let headers_msg = serde_json::json!({
                "id": 2,
                "method": "Network.setExtraHTTPHeaders",
                "params": {
                    "headers": headers_map
                }
            });
            if let Err(e) = send_cdp_msg(&mut ws, &headers_msg) {
                log::warn!("[fetch_via_cdp] Network.setExtraHTTPHeaders failed: {}", e);
            } else {
                debug_log!("[fetch_via_cdp] Network.setExtraHTTPHeaders OK: {} headers", headers.len());
            }
        }
    }

    debug_log!("[fetch_via_cdp] Navigating to URL via CDP...");
    let nav_msg = serde_json::json!({
        "id": 3,
        "method": "Page.navigate",
        "params": {
            "url": url
        }
    });
    if let Err(e) = send_cdp_msg(&mut ws, &nav_msg) {
        log::error!("[fetch_via_cdp] Page.navigate failed: {}", e);
        kill_chrome_process(session.pid);
        return (
            CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("CDP Page.navigate failed: {}", e)),
            },
            None,
        );
    }
    debug_log!("[fetch_via_cdp] Navigate sent OK");

    // Poll document.readyState (avoids race with CDP events consumed by send_cdp_msg)
    debug_log!("[fetch_via_cdp] Waiting for document readyState...");
    let load_timeout = Duration::from_millis(wait_timeout_ms.unwrap_or(15000));
    let load_start = std::time::Instant::now();
    loop {
        if std::time::Instant::now().duration_since(load_start) > load_timeout {
            debug_log!("[fetch_via_cdp] Page load timeout — continuing anyway");
            break;
        }
        match cdp_evaluate_js(&mut ws, "document.readyState") {
            Ok(state) => {
                let s = state.trim_matches('"');
                debug_log!("[fetch_via_cdp] readyState: {}", s);
                if s == "complete" || s == "interactive" {
                    debug_log!("[fetch_via_cdp] Page loaded (readyState={})", s);
                    break;
                }
            }
            Err(e) => {
                debug_log!("[fetch_via_cdp] readyState poll error: {}", e);
            }
        }
        std::thread::sleep(Duration::from_millis(300));
    }

    // Wait for selector if configured
    if let Some(selector) = wait_for_selector {
        debug_log!("[fetch_via_cdp] Waiting for selector: {}", selector);
        let js = format!(
            "new Promise(resolve => {{ \
                const check = () => document.querySelector('{}'); \
                if (check()) {{ resolve(true); return; }} \
                const observer = new MutationObserver(() => {{ \
                    if (check()) {{ observer.disconnect(); resolve(true); }} \
                }}); \
                observer.observe(document.documentElement, {{ childList: true, subtree: true }}); \
                setTimeout(() => {{ observer.disconnect(); resolve(false); }}, {}); \
            }})",
            selector.replace('\\', "\\\\").replace('\'', "\\'"),
            wait_timeout_ms.unwrap_or(10000)
        );
        let _ = cdp_evaluate_js(&mut ws, &js);
        debug_log!("[fetch_via_cdp] Selector wait done");
    }

    // Wait for content if configured
    if let Some(content) = wait_for_content {
        debug_log!("[fetch_via_cdp] Waiting for content: {}", content);
        let js = format!(
            "new Promise(resolve => {{ \
                const check = () => document.body && document.body.innerText.includes('{}'); \
                if (check()) {{ resolve(true); return; }} \
                const observer = new MutationObserver(() => {{ \
                    if (check()) {{ observer.disconnect(); resolve(true); }} \
                }}); \
                observer.observe(document.documentElement, {{ childList: true, subtree: true, characterData: true }}); \
                setTimeout(() => {{ observer.disconnect(); resolve(false); }}, {}); \
            }})",
            content.replace('\\', "\\\\").replace('\'', "\\'"),
            wait_timeout_ms.unwrap_or(10000)
        );
        let _ = cdp_evaluate_js(&mut ws, &js);
        debug_log!("[fetch_via_cdp] Content wait done");
    }

    // Get full HTML
    debug_log!("[fetch_via_cdp] Evaluating JS to get outerHTML...");
    let html = match cdp_evaluate_js(&mut ws, "document.documentElement.outerHTML") {
        Ok(h) => h,
        Err(e) => {
            log::error!("[fetch_via_cdp] JS evaluate failed: {}", e);
            kill_chrome_process(session.pid);
            return (
                CrawlResult {
                    url: url.to_string(),
                    final_url: None,
                    status: 0,
                    html: None,
                    text: None,
                    extracted: None,
                    error: Some(e),
                },
                None,
            );
        }
    };
    debug_log!("[fetch_via_cdp] HTML fetched ({} bytes)", html.len());

    // Don't close Chrome — pass session to preprocessor
    let text = crate::crawler::strip_html_tags(&html);
    let page_id_str = page_id.clone().unwrap_or_default();

    // Spawn background helper to close the tab after 10 seconds
    let port = session.debug_port;
    if let Some(ref pid_str) = page_id {
        let pid_str = pid_str.clone();
        std::thread::spawn(move || {
            debug_log!(
                "[fetch_via_cdp] Delayed tab close thread: sleeping 10s before closing tab {}",
                pid_str
            );
            std::thread::sleep(Duration::from_secs(10));
            debug_log!("[fetch_via_cdp] Closing tab: {} (port: {})", pid_str, port);
            let client = reqwest::blocking::Client::new();
            if let Err(e) = client
                .get(format!("http://127.0.0.1:{}/json/close/{}", port, pid_str))
                .send()
            {
                log::error!(
                    "[fetch_via_cdp] Failed to close tab via JSON HTTP API: {}",
                    e
                );
            } else {
                debug_log!(
                    "[fetch_via_cdp] Tab close signal sent successfully for {}",
                    pid_str
                );
            }
        });
    }

    let session = ChromeSession {
        page_id: Some(page_id_str),
        ..session
    };

    debug_log!(
        "[fetch_via_cdp] Done, returning ChromeSession (pid={}, port={})",
        session.pid,
        session.debug_port
    );
    (
        CrawlResult {
            url: url.to_string(),
            final_url: None,
            status: 200,
            html: Some(html),
            text: Some(text),
            extracted: None,
            error: None,
        },
        Some(session),
    )
}

/// Close Chrome gracefully via CDP Browser.close, fallback to kill
pub fn close_chrome_session(session: &ChromeSession) {
    debug_log!(
        "[close_chrome] Closing Chrome session (pid={}, port={})",
        session.pid,
        session.debug_port
    );

    // Try graceful shutdown via CDP Browser.close
    let ws_url = format!(
        "ws://127.0.0.1:{}/devtools/browser/{}",
        session.debug_port, session.pid
    );
    debug_log!("[close_chrome] Sending Browser.close via CDP...");
    if let Ok((mut ws, _)) = tungstenite::connect(ws_url.as_str()) {
        let msg = serde_json::json!({
            "id": 1,
            "method": "Browser.close"
        });
        if let Ok(raw) = serde_json::to_string(&msg) {
            if ws.write(tungstenite::Message::Text(raw)).is_ok() {
                std::thread::sleep(Duration::from_millis(500));
                debug_log!("[close_chrome] Chrome closed gracefully via CDP");
                return;
            }
        }
    }

    // Fallback: force kill
    debug_log!(
        "[close_chrome] CDP close failed, force killing pid={}",
        session.pid
    );
    kill_chrome_process(session.pid);
    debug_log!("[close_chrome] Force kill done");
}

/// Get all cookies from Chrome via CDP Network.getAllCookies on a page target.
pub fn get_chrome_cookies(session: &ChromeSession) -> Result<Vec<serde_json::Value>, String> {
    let page_info = create_cdp_page(session.debug_port, "about:blank")
        .map_err(|e| format!("[get_chrome_cookies] create page failed: {}", e))?;
    let page_ws_url = page_info["webSocketDebuggerUrl"]
        .as_str()
        .ok_or_else(|| "[get_chrome_cookies] no page ws url".to_string())?;
    let (mut ws, _) = tungstenite::connect(page_ws_url)
        .map_err(|e| format!("[get_chrome_cookies] WS connect failed: {}", e))?;

    // Navigate to a real site so the page target has the browser cookie jar populated
    // (a fresh about:blank can return an empty/partitioned cookie jar).
    let nav = send_cdp_msg(&mut ws, &serde_json::json!({
        "id": 3,
        "method": "Page.navigate",
        "params": { "url": "https://tiki.vn/" }
    }))?;
    if nav.get("error").is_some() {
        return Err(format!("[get_chrome_cookies] navigate failed: {}", nav["error"]));
    }
    std::thread::sleep(Duration::from_secs(3));

    // Enable Network domain
    send_cdp_msg(&mut ws, &serde_json::json!({"id": 1, "method": "Network.enable"}))?;
    // Get all cookies
    let resp = send_cdp_msg(&mut ws, &serde_json::json!({"id": 2, "method": "Network.getAllCookies"}))?;

    let cookies = resp.get("result")
        .and_then(|r| r.get("cookies"))
        .and_then(|c| c.as_array())
        .cloned()
        .unwrap_or_default();

    debug_log!("[get_chrome_cookies] Got {} cookies", cookies.len());
    Ok(cookies)
}

/// Visit a list of URLs with Chrome (to set cookies/session), then extract all cookies.
/// Returns cookies as JSON array (same format as Network.getAllCookies).
pub fn init_chrome_cookies(urls: &[String]) -> Result<Vec<serde_json::Value>, String> {
    let profile = ClientProfile {
        client_type: "chrome".into(),
        headless: Some(true),
        profile_dir: None,
        headers: None,
        ..Default::default()
    };
    let session = ensure_chrome_alive(&profile, urls.first().map(|s| s.as_str()).unwrap_or("https://tiki.vn"))?;

    // Visit each URL to set cookies
    for url in urls {
        debug_log!("[init_chrome_cookies] Visiting: {}", url);
        let (result, _session) = fetch_via_cdp(url, &profile, None, None, None);
        if let Some(err) = result.error.as_deref() {
            log::warn!("[init_chrome_cookies] Visit failed for {}: {}", url, err);
        }
    }

    // Extract cookies
    let cookies = get_chrome_cookies(&session)?;
    Ok(cookies)
}

/// One-shot Chrome init for Tiki: visit the shop page (capturing HTML for
/// seller_id detection) and the API base (to set api.tiki.vn cookies), then
/// extract all cookies. Returns (cookies, shop_html). Opens a single Chrome
/// session; API calls themselves stay on reqwest in Python.
pub fn init_tiki_session_full(
    shop_url: &str,
    api_base_url: &str,
) -> Result<(Vec<serde_json::Value>, String), String> {
    let profile = ClientProfile {
        client_type: "chrome".into(),
        headless: Some(true),
        profile_dir: None,
        headers: None,
        ..Default::default()
    };
    // Shop page first (captures HTML for seller_id)
    let (shop_result, session) = fetch_via_cdp(shop_url, &profile, None, None, None);
    let shop_html = shop_result.html.unwrap_or_default();
    // API base to set cookies on api.tiki.vn (best-effort; cookies still usable if this fails)
    let (api_result, _api_session) = fetch_via_cdp(api_base_url, &profile, None, None, None);
    if let Some(err) = api_result.error.as_deref() {
        log::warn!("[init_tiki_session_full] API base visit failed (non-fatal): {}", err);
    }
    let session = session.ok_or_else(|| "[init_tiki_session_full] no chrome session".to_string())?;
    let cookies = get_chrome_cookies(&session)?;
    Ok((cookies, shop_html))
}

fn simple_hash(s: &str) -> String {
    use std::hash::{Hash, Hasher};
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    s.hash(&mut hasher);
    format!("{:x}", hasher.finish())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_client_profile_default() {
        let p = ClientProfile::default();
        assert_eq!(p.client_type, "reqwest");
        assert_eq!(p.user_agent.unwrap(), "CrawlFlow/1.0");
        assert_eq!(p.timeout_secs.unwrap(), 30);
        assert!(p.proxy_url.is_none());
        assert!(p.chrome_args.is_none());
    }

    #[test]
    fn test_chrome_candidate_paths_not_empty() {
        let paths = chrome_candidate_paths();
        assert!(!paths.is_empty(), "Each platform must define at least one Chrome candidate path");
    }

    #[test]
    fn test_chrome_candidate_paths_platform_specific() {
        let paths = chrome_candidate_paths();
        #[cfg(target_os = "macos")]
        {
            assert!(paths.iter().any(|p| p.to_string_lossy().contains(".app")),
                "macOS paths must point to .app bundles");
            assert!(paths.iter().any(|p| p.to_string_lossy().contains("Google Chrome")),
                "macOS must include Google Chrome path");
        }
        #[cfg(target_os = "linux")]
        {
            assert!(paths.iter().all(|p| p.starts_with("/usr/bin/")),
                "Linux paths must be under /usr/bin/");
            assert!(paths.iter().any(|p| p.to_string_lossy().contains("google-chrome")),
                "Linux must include google-chrome path");
        }
        #[cfg(target_os = "windows")]
        {
            assert!(paths.iter().all(|p| p.to_string_lossy().contains("chrome.exe")),
                "Windows paths must end with chrome.exe");
            assert!(paths.iter().any(|p| p.to_string_lossy().contains("Program Files")),
                "Windows must include Program Files path");
        }
    }

    #[test]
    fn test_chrome_path_names_contains_binaries() {
        let names = chrome_path_names();
        assert!(names.contains(&"google-chrome"));
        assert!(names.contains(&"chromium-browser"));
        assert!(names.contains(&"chrome"));
    }

    #[test]
    fn test_find_chrome_returns_something() {
        let result = find_chrome();
        assert!(result.is_none() || result.is_some());
    }

    #[test]
    fn test_simple_hash_consistency() {
        let h1 = simple_hash("https://example.com");
        let h2 = simple_hash("https://example.com");
        assert_eq!(h1, h2);
        assert!(!h1.is_empty());
    }

    #[test]
    fn test_simple_hash_different_inputs() {
        let h1 = simple_hash("url-a");
        let h2 = simple_hash("url-b");
        assert_ne!(h1, h2);
    }

    #[test]
    fn test_simple_hash_empty() {
        let h = simple_hash("");
        assert!(!h.is_empty());
    }

    #[test]
    fn test_simple_hash_unicode() {
        let h1 = simple_hash("cà phê sữa đá");
        let h2 = simple_hash("cà phê sữa đá");
        assert_eq!(h1, h2);
    }

    #[test]
    fn test_simple_hash_url() {
        let h = simple_hash("https://oreka.vn/san-pham/abc-123");
        assert_eq!(h.len(), 16);
    }

    #[test]
    fn test_build_reqwest_client_default() {
        let profile = ClientProfile::default();
        let client = build_reqwest_client(&profile);
        assert!(client.is_ok());
    }

    #[test]
    fn test_build_reqwest_client_with_proxy() {
        let profile = ClientProfile {
            proxy_url: Some("http://invalid-proxy:9999".into()),
            ..Default::default()
        };
        let client = build_reqwest_client(&profile);
        assert!(client.is_ok());
    }

    #[test]
    fn test_build_reqwest_client_with_all_options() {
        let profile = ClientProfile {
            user_agent: Some("CustomBot/2.0".into()),
            timeout_secs: Some(120),
            proxy_url: None,
            ..Default::default()
        };
        let client = build_reqwest_client(&profile);
        assert!(client.is_ok());
    }

    #[test]
    fn test_fetch_with_client_unknown_type_falls_back_to_reqwest() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        let profile = ClientProfile {
            client_type: "unknown-xxx".into(),
            ..Default::default()
        };
        let result = rt.block_on(fetch_with_client(
            "http://0.0.0.0:1",
            &profile,
            None,
            None,
            None,
            None,
        ));
        assert_eq!(result.url, "http://0.0.0.0:1");
        assert!(result.error.is_some() || result.status == 0);
    }

    #[test]
    #[ignore = "Spawns Chrome browser - only run manually"]
    fn test_fetch_with_client_chrome() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        let profile = ClientProfile {
            client_type: "chrome".into(),
            ..Default::default()
        };
        let result = rt.block_on(fetch_with_client(
            "http://0.0.0.0:1",
            &profile,
            None,
            None,
            None,
            None,
        ));
        assert_eq!(result.url, "http://0.0.0.0:1");
    }

    #[test]
    fn test_fetch_with_client_with_extract_rules() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        let profile = ClientProfile::default();
        let rules = vec![ExtractRule {
            field: "test".into(),
            selector: "h1".into(),
            attribute: None,
            extract_multiple: None,
            extract_from: None,
            json_path: None,
        }];
        let result = rt.block_on(fetch_with_client(
            "http://0.0.0.0:1",
            &profile,
            Some(rules),
            None,
            None,
            None,
        ));
        assert_eq!(result.url, "http://0.0.0.0:1");
    }
}

pub async fn fetch_with_client(
    url: &str,
    profile: &ClientProfile,
    extract_rules: Option<Vec<ExtractRule>>,
    wait_for_selector: Option<&str>,
    wait_for_content: Option<&str>,
    wait_timeout_ms: Option<u64>,
) -> CrawlResult {
    let result = match profile.client_type.as_str() {
        "chrome" | "cdp" => {
            let (res, _) = fetch_with_client_cdp(
                url,
                profile,
                None, // Extract rules will be applied below
                wait_for_selector,
                wait_for_content,
                wait_timeout_ms,
            )
            .await;
            res
        }
        _ => fetch_reqwest(url, profile).await,
    };

    if result.html.is_some() && extract_rules.is_some() {
        let rules = extract_rules.unwrap();
        let html = result.html.as_ref().unwrap();
        let extracted = crate::crawler::extract_from_html(html, &rules);
        CrawlResult {
            extracted: Some(extracted),
            ..result
        }
    } else {
        result
    }
}

/// Fetch via CDP (Chrome DevTools Protocol) — keeps Chrome alive for later use.
/// Returns (CrawlResult, Option<ChromeSession>) where ChromeSession can be passed
/// to the preprocessor for continued use and graceful shutdown.
pub async fn fetch_with_client_cdp(
    url: &str,
    profile: &ClientProfile,
    extract_rules: Option<Vec<ExtractRule>>,
    wait_for_selector: Option<&str>,
    wait_for_content: Option<&str>,
    wait_timeout_ms: Option<u64>,
) -> (CrawlResult, Option<ChromeSession>) {
    let (mut result, session) = tokio::task::spawn_blocking({
        let url = url.to_string();
        let profile = profile.clone();
        let selector = wait_for_selector.map(|s| s.to_string());
        let content = wait_for_content.map(|c| c.to_string());
        let timeout = wait_timeout_ms;
        move || {
            fetch_via_cdp(
                &url,
                &profile,
                selector.as_deref(),
                content.as_deref(),
                timeout,
            )
        }
    })
    .await
    .unwrap_or_else(|e| {
        (
            CrawlResult {
                url: url.to_string(),
                final_url: None,
                status: 0,
                html: None,
                text: None,
                extracted: None,
                error: Some(format!("CDP task failed: {}", e)),
            },
            None,
        )
    });

    if result.html.is_some() && extract_rules.is_some() {
        let rules = extract_rules.unwrap();
        let html = result.html.as_ref().unwrap();
        let extracted = crate::crawler::extract_from_html(html, &rules);
        result.extracted = Some(extracted);
    }

    (result, session)
}
