//! Profile-scoped system menu. The local service owns all task data.
//! The menu only receives counts, neutral labels and opaque event addresses.
use crate::{
    ipc::{Hub, Options, Worker},
    workspace::Desktop,
};
use async_channel::Sender;
use gpui::{prelude::*, *};
use serde_json::{Value, json};
use std::time::Duration;

#[path = "shutdown.rs"]
mod shutdown;
pub use shutdown::{Command as StopCommand, Screen as StopScreen};

#[cfg(windows)]
#[path = "tray_windows.rs"]
mod platform;

#[cfg(target_os = "macos")]
#[path = "tray_macos.rs"]
mod platform;

#[cfg(target_os = "linux")]
#[path = "tray_linux.rs"]
mod platform;

#[cfg(not(target_os = "linux"))]
pub use platform::COMBO;

#[derive(Clone, Debug)]
pub enum Action {
    Open,
    New(Option<Value>),
    Activated(WindowId),
    WindowsReady,
    Refresh,
    Inbox,
    Exit,
    Toggle(&'static str),
    Notice(u32),
    Menu,
    Suspend,
    Resume,
    #[cfg(windows)]
    DisplayChanged,
    ShellReset,
    PermissionDenied,
    #[cfg(windows)]
    Park(WindowId, Option<u64>),
    Closed(WindowId),
    Tick,
    Reply(Option<Value>),
    Reconnect(WindowId),
    Stop(WindowId, StopCommand, u64),
    StopReply(u64, Option<Value>),
    #[cfg(feature = "lab")]
    Test(String),
}

#[derive(Clone, PartialEq, Default)]
pub struct Status {
    pub windows: bool,
    pub tray: bool,
    pub keys: bool,
    pub notify: bool,
    pub tooltip: String,
    pub alert: bool,
    pub words: Value,
    pub counts: Value,
    pub version: u64,
}

impl Status {
    pub fn label(&self, key: &str) -> String {
        self.words[key]
            .as_str()
            .unwrap_or(match key {
                "trayOpen" => "Открыть / Open",
                "trayQuit" => "Выйти из Desktop / Exit Desktop",
                "trayOffline" => "Нет связи / Offline",
                _ => "Stolz AI",
            })
            .to_owned()
    }
    #[cfg(not(target_os = "linux"))]
    pub fn menu(&self, hotkey: bool) -> Vec<(String, Action, bool)> {
        if self.words.is_null() {
            return vec![
                (self.label("trayOpen"), Action::Open, false),
                (self.label("trayQuit"), Action::Exit, false),
            ];
        }
        let shortcut = if self.keys && !hotkey {
            "trayConflict"
        } else {
            "trayShortcut"
        };
        let separator = (String::new(), Action::Open, false);
        let mut items = vec![
            (self.label("trayOpen"), Action::Open, false),
            (
                format!(
                    "{} · {}",
                    self.label("trayInbox"),
                    self.counts["pending"].as_u64().unwrap_or(0)
                ),
                Action::Inbox,
                false,
            ),
            separator.clone(),
            (
                self.label("trayNotify"),
                Action::Toggle("notifications"),
                self.notify,
            ),
            (
                format!("{} · {COMBO}", self.label(shortcut)),
                Action::Toggle("shortcut"),
                self.keys,
            ),
            separator,
            (self.label("trayQuit"), Action::Exit, false),
        ];
        if self.windows {
            items.insert(1, (self.label("trayNewWindow"), Action::New(None), false));
        }
        items
    }
    fn update(&mut self, data: &mut Value) {
        if let Some(words) = data.get_mut("words") {
            self.words = words.take()
        }
        self.counts = data["counts"].take();
        self.tray = data["options"]["tray"] == true;
        self.keys = data["options"]["shortcut"] == true;
        self.notify = data["options"]["notifications"] == true;
        self.version = data["options"]["revision"].as_u64().unwrap_or(0);
        let waiting = self.counts["questions"].as_u64().unwrap_or(0);
        self.alert = self.counts["pending"].as_u64().unwrap_or(0) > 0;
        self.tooltip = format!("Stolz AI · {}: {waiting}", self.label("trayQuestions"));
    }
}

#[derive(Clone, Copy, PartialEq, Default, Debug)]
pub struct Capability {
    pub tray: bool,
    pub shortcut: bool,
}

#[derive(Clone)]
pub struct Panel {
    pub tx: Sender<Action>,
    pub status: Status,
    pub supported: Capability,
    pub denied: bool,
    pub gap: bool,
    pub suspended: bool,
    pub multiple: bool,
}

impl Panel {
    pub fn emit(&self, action: Action) {
        let _ = self.tx.try_send(action);
    }
}

#[cfg(windows)]
struct EmptySurface;

#[cfg(windows)]
impl Render for EmptySurface {
    fn render(&mut self, _: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        div().size_full().bg(rgb(0x15181c))
    }
}

struct Shell {
    #[cfg(windows)]
    empty: Option<WindowHandle<Desktop>>,
    native: platform::Native,
    source: Worker,
    stop: shutdown::Control,
    opts: Options,
    panel: Panel,
    profile: String,
    notice: Option<(u32, Value)>,
    sequence: u32,
    view: Option<WindowHandle<Desktop>>,
    windows: Vec<WindowHandle<Desktop>>,
    hub: Hub,
    instance: u64,
    cycle: u64,
    busy: bool,
    online: bool,
    retry: Vec<WindowId>,
    restart_pending: bool,
    request: Option<&'static str>,
    pending: Option<&'static str>,
    #[cfg(feature = "lab")]
    runs: u32,
}

impl Shell {
    fn transmit(&mut self, request: Value, cx: &mut AsyncApp) {
        if self.busy {
            return;
        }
        self.busy = true;
        let tx = self.panel.tx.clone();
        let reply = self.source.replies.clone();
        if !self.source.request(request) {
            self.panel.emit(Action::Reply(None));
            return;
        }
        cx.spawn(async move |_| {
            let _ = tx.send(Action::Reply(reply.recv().await.ok())).await;
        })
        .detach();
    }

    fn poll(&mut self, cx: &mut AsyncApp) {
        let enabled = self.panel.supported.tray && !self.panel.suspended && !self.panel.denied;
        self.transmit(
            json!({"op":"pulse","allow":enabled,"expectedProfile":self.profile}),
            cx,
        )
    }

    fn inform(&self, cx: &mut AsyncApp) {
        for view in &self.windows {
            let _ = view.update(cx, |state, _, cx| {
                state.panel_update(self.panel.clone(), cx);
            });
        }
    }

    fn toggle(&mut self, k: &'static str, cx: &mut AsyncApp) {
        if self.busy {
            self.pending = Some(k);
            return;
        }
        let s = &self.panel.status;
        let value = match k {
            "shortcut" => !s.keys,
            "tray" => !s.tray,
            "notifications" => !s.notify,
            _ => return,
        };
        if !self.online {
            return;
        }
        self.request = Some(k);
        self.transmit(
            json!({"op":"set","key":k,"value":value,"revision":s.version}),
            cx,
        )
    }

    fn reply(&mut self, reply: Option<Value>, cx: &mut AsyncApp) {
        self.busy = false;
        let action = self.request.take();
        if let Some(mut response) = reply.filter(|r| r["ok"] == true) {
            let mut data = response["value"].take();
            if data["idle"] != true {
                let Some(profile) = data["profile"].as_str() else {
                    return;
                };
                if !self.profile.is_empty() && self.profile != profile {
                    self.disconnected(cx);
                    return;
                }
                self.profile = profile.to_owned();
                self.online = true;
                self.panel.gap |= data["gap"] == true;
                self.panel.status.update(&mut data);
                if action == Some("notifications") {
                    self.panel.denied = false;
                    if self.panel.status.notify {
                        self.native.ask_permission()
                    }
                }
                let s = &self.panel.status;
                self.panel.supported = self.native.apply(s);
                if !s.notify || !self.panel.supported.tray {
                    self.notice = None
                }
                if !self.panel.suspended
                    && s.notify
                    && self.panel.supported.tray
                    && !self.panel.denied
                    && let Some(kind) = data["notice"]["kind"].as_str()
                {
                    let word = match kind {
                        "question" => "trayQuestion",
                        "result" => "trayResult",
                        "action" => "trayAction",
                        _ => "trayBatch",
                    };
                    self.sequence = self.sequence.saturating_add(1);
                    self.notice = None;
                    if self.native.show(self.sequence, &s.label(word)) {
                        let event = &data["notice"];
                        self.notice = Some((
                            self.sequence,
                            json!({"op":"notification","profile":self.profile,
                            "id":event["id"],"event":event["event"]}),
                        ));
                    } else {
                        self.panel.emit(Action::PermissionDenied);
                    }
                }
                self.inform(cx);
            }
            if let Some(key) = self.pending.take() {
                self.toggle(key, cx)
            }
        } else {
            self.disconnected(cx);
        }
    }

    fn disconnected(&mut self, cx: &mut AsyncApp) {
        self.online = false;
        self.pending = None;
        self.notice = None;
        let s = &mut self.panel.status;
        s.tooltip = format!("Stolz AI · {}", s.label("trayOffline"));
        s.alert = true;
        self.panel.supported = self.native.apply(s);
        self.inform(cx);
    }

    fn reconnect(&mut self, cx: &mut AsyncApp) {
        if self.busy || self.stopping() {
            return;
        }
        let mut options = self.opts.clone();
        options.existing |= self.retry.is_empty();
        options.indicator = true;
        self.source = Worker::new(options);
        self.poll(cx);
    }

    fn remember(&mut self, view: WindowHandle<Desktop>) {
        self.windows.retain(|v| v.window_id() != view.window_id());
        self.windows.push(view);
        self.view = Some(view);
        self.panel.multiple = self.windows.len() > 1;
    }

    fn forget(&mut self, id: WindowId) {
        self.retry.retain(|requested| *requested != id);
        if self.retry.is_empty() {
            self.restart_pending = false;
        }
        self.windows.retain(|v| v.window_id() != id);
        self.view = self.windows.last().copied();
        self.panel.multiple = self.windows.len() > 1;
    }

    #[cfg(windows)]
    fn recover_positions(&self, cx: &mut AsyncApp) {
        for handle in &self.windows {
            let _ = handle.update(cx, |_, w, _| platform::recover_position(w));
        }
    }

    fn refresh_windows(&mut self, cx: &mut AsyncApp) {
        if self.panel.suspended || self.windows.is_empty() {
            return;
        }
        self.cycle += 1;
        for handle in &self.windows {
            let _ = handle.update(cx, |state, w, cx| {
                state.poll_window(self.cycle, w, cx);
            });
        }
    }

    async fn reveal(&mut self, cx: &mut AsyncApp, mut action: Option<Value>) -> bool {
        let testing = self.opts.smoke;
        let wanted = action.as_ref().and_then(|a| a["id"].as_str());
        let matched = wanted.and_then(|id| {
            self.windows.iter().rev().copied().find(|h| {
                h.update(cx, |d, _, _| {
                    d.task["id"] == id && d.task["preview"] != true && d.task["coordinator"] != true
                })
                .unwrap_or(false)
            })
        });
        if let Some(handle) = matched.or(self.view) {
            let existing = handle.update(cx, |state, w, cx| {
                if !testing {
                    #[cfg(windows)]
                    platform::visible(w, true);
                    w.activate_window();
                }
                state.show_event(action.take(), w, cx);
            });
            if existing.is_ok() {
                self.remember(handle);
                if !testing {
                    cx.update(|a| a.activate(true))
                }
                return true;
            }
            self.forget(handle.window_id());
        }
        self.open_window(cx, action).await
    }

    async fn open_window(&mut self, cx: &mut AsyncApp, action: Option<Value>) -> bool {
        let testing = self.opts.smoke;
        let mut options = self.opts.clone();
        options.existing = true;
        options.profile = self.profile.clone();
        self.instance += 1;
        let worker = self.hub.window(self.instance, 1);
        let panel = self.panel.clone();
        let connecting = self.profile.is_empty() && self.busy;
        #[cfg(windows)]
        if let Some(empty) = self.empty.take() {
            let next = AnyWindowHandle::from(empty).update(cx, |_, w, cx| {
                w.replace_root(cx, |w, cx| {
                    let mut view = Desktop::new(options, worker, w, cx);
                    view.attach(panel, action, connecting);
                    view
                });
                if !testing {
                    if !platform::visible(w, true) {
                        return false;
                    }
                    w.activate_window();
                }
                true
            });
            if !next.unwrap_or(false) {
                return false;
            }
            self.remember(empty);
            if !testing {
                cx.update(|a| a.activate(true))
            }
            return true;
        }
        let open = cx.update(|app| {
            let display = app.primary_display();
            let available = display.as_ref().map(|d| d.visible_bounds());
            let normal = size(px(1180.), px(800.));
            let bounds = available.map_or_else(
                || Bounds::centered(None, normal, app),
                |area| {
                    let width = normal.width.min(area.size.width);
                    let height = normal.height.min(area.size.height);
                    let offset = px(((self.instance - 1) % 6) as f32 * 24.);
                    let x = area.size.width - width;
                    let y = area.size.height - height;
                    Bounds {
                        origin: area.origin
                            + point((x * 0.5 + offset).min(x), (y * 0.5 + offset).min(y)),
                        size: size(width, height),
                    }
                },
            );
            let setup = WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                window_min_size: Some(size(px(420.), px(420.))),
                // The portable acceptance run needs a mapped window. Only
                // internal lab scenarios deliberately use hidden surfaces.
                show: !testing || cfg!(all(feature = "portable", not(feature = "lab"))),
                focus: !testing,
                ..Default::default()
            };
            app.open_window(setup, move |w, cx| {
                w.set_window_title("Stolz AI");
                cx.new(|cx| {
                    let mut view = Desktop::new(options, worker, w, cx);
                    view.attach(panel, action, connecting);
                    view
                })
            })
        });
        let Ok(view) = open.await else { return false };
        #[cfg(feature = "lab")]
        if self.opts.scenario == "windows" {
            // Hidden GPUI surfaces start at 1×1 until their first resize event.
            let _ = view.update(cx, |_, w, _| w.resize(size(px(1180.), px(800.))));
        }
        self.remember(view);
        self.inform(cx);
        if !testing {
            cx.update(|a| a.activate(true))
        }
        true
    }

    async fn dispatch(&mut self, a: Action, cx: &mut AsyncApp) -> bool {
        let action = if matches!(a, Action::Menu) {
            let Some(chosen) = self.native.popup() else {
                return true;
            };
            chosen
        } else {
            a
        };
        match action {
            Action::Stop(id, command, generation) => self.stop_action(id, command, generation, cx),
            Action::StopReply(generation, reply) => return self.stop_reply(generation, reply, cx),
            Action::Refresh
            | Action::Tick
            | Action::New(_)
            | Action::Reconnect(_)
            | Action::Toggle(_)
            | Action::Notice(_)
            | Action::Inbox
                if self.stopping() => {}
            Action::Open if self.stopping() => {
                if let Some(view) = self.view {
                    let _ = view.update(cx, |_, w, _| w.activate_window());
                }
            }
            Action::Refresh => self.refresh_windows(cx),
            Action::Activated(id) => {
                if let Some(view) = self.windows.iter().copied().find(|h| h.window_id() == id) {
                    self.remember(view);
                }
            }
            Action::WindowsReady if !self.panel.status.windows => {
                self.panel.status.windows = true;
                self.panel.supported = self.native.apply(&self.panel.status);
                self.inform(cx);
            }
            Action::New(target) if self.panel.status.windows => {
                let action = match target {
                    Some(v) if v["op"] == "notification" => v,
                    other => json!({"op":"new-window","target":other}),
                };
                if !self.open_window(cx, Some(action)).await {
                    if let Some(h) = self.view {
                        let _ = h.update(cx, |d, _, cx| d.window_failed(cx));
                    }
                }
            }
            Action::Open | Action::Notice(_) | Action::Inbox => {
                if !self.online {
                    self.reconnect(cx)
                }
                let inbox = || json!({"op":"attention","offset":0});
                let intent = match action {
                    Action::Inbox => Some(inbox()),
                    Action::Notice(id) => Some(
                        self.notice
                            .take()
                            .filter(|(k, _)| *k == id)
                            .map(|p| p.1)
                            .unwrap_or_else(inbox),
                    ),
                    _ => None,
                };
                if intent.is_some() {
                    self.panel.gap = false
                }
                return self.reveal(cx, intent).await;
            }
            Action::Exit => {
                for view in self.windows.iter().rev() {
                    if view
                        .update(cx, |d, w, cx| d.confirm_exit(w, cx))
                        .unwrap_or(false)
                    {
                        return true;
                    }
                }
                return false;
            }
            #[cfg(windows)]
            Action::Park(id, discard) => {
                self.closing_view(id, cx);
                if let Some(view) = self.windows.iter().copied().find(|h| h.window_id() == id) {
                    // The click can race a change of editor or stop confirmation.
                    if !view
                        .update(cx, |d, w, cx| d.allow_park(discard, w, cx))
                        .unwrap_or(false)
                    {
                        return true;
                    }
                    if self.stopping() {
                        let _ = view.update(cx, |_, w, _| w.remove_window());
                        return self.windows.len() > 1;
                    }
                    if self.windows.len() > 1 {
                        self.forget(id);
                        self.inform(cx);
                        let _ = view.update(cx, |_, w, _| w.remove_window());
                        return true;
                    }
                    let parked = AnyWindowHandle::from(view)
                        .update(cx, |_, w, cx| {
                            if !self.panel.supported.tray || !platform::visible(w, false) {
                                w.remove_window();
                                return false;
                            }
                            // Discard the workspace, its helper and all subscriptions.
                            // A blank frame must replace the last rendered task.
                            w.replace_root(cx, |_, _| EmptySurface);
                            w.draw(cx).clear(cx);
                            true
                        })
                        .unwrap_or(false);
                    if parked {
                        self.forget(id);
                        self.empty = Some(view);
                    }
                }
            }
            Action::Closed(id) => {
                self.closing_view(id, cx);
                #[cfg(windows)]
                if self.empty.is_some_and(|handle| handle.window_id() == id) {
                    self.empty = None;
                }
                self.forget(id);
                self.inform(cx);
                if self.windows.is_empty() && (self.stopping() || !self.panel.supported.tray) {
                    return false;
                }
            }
            Action::ShellReset => {
                self.native.reset();
                self.panel.supported = self.native.apply(&self.panel.status);
                self.inform(cx);
                if !self.panel.supported.tray && self.view.is_none() {
                    return false;
                }
            }
            // Resolution can change while the session is still disconnected.
            // That is not an unlock or a reason to poll hidden workspaces.
            #[cfg(windows)]
            Action::DisplayChanged if !self.panel.suspended => self.recover_positions(cx),
            Action::Suspend | Action::Resume => {
                self.panel.suspended = matches!(action, Action::Suspend);
                self.notice = None;
                self.inform(cx);
                if !self.panel.suspended {
                    #[cfg(windows)]
                    self.recover_positions(cx);
                    self.refresh_windows(cx);
                    if self.online {
                        self.poll(cx)
                    } else {
                        self.reconnect(cx)
                    }
                }
            }
            Action::Toggle(key) => self.toggle(key, cx),
            Action::Tick if self.online => self.poll(cx),
            Action::Reply(reply) => {
                self.reply(reply, cx);
                if std::mem::take(&mut self.restart_pending) {
                    self.reconnect(cx);
                } else {
                    for id in std::mem::take(&mut self.retry) {
                        if let Some(view) = self.windows.iter().find(|h| h.window_id() == id) {
                            let _ = view.update(cx, |d, w, cx| {
                                if self.online {
                                    if d.options.profile.is_empty() {
                                        d.options.profile.clone_from(&self.profile);
                                    }
                                    d.connected(w, cx);
                                } else {
                                    d.connection_failed(cx);
                                }
                            });
                        }
                    }
                }
            }
            Action::PermissionDenied => {
                self.panel.denied = true;
                self.inform(cx)
            }
            Action::Reconnect(id) => {
                if self.windows.iter().any(|w| w.window_id() == id) && !self.retry.contains(&id) {
                    // One explicit launch can serve all requesting windows.
                    self.retry.push(id);
                    if !self.busy {
                        self.reconnect(cx);
                    } else if self.retry.len() == 1 {
                        self.restart_pending = true;
                    }
                }
            }
            #[cfg(feature = "lab")]
            Action::Test(name) => return self.exercise(&name, cx).await,
            _ => {}
        }
        true
    }
}
pub fn run(options: Options) -> bool {
    use std::{cell::Cell, rc::Rc};
    let interactive = !options.smoke;
    let (tx, rx) = async_channel::bounded(64);
    let mut helper = options.clone();
    helper.indicator = true;
    let feed = Worker::new(helper);
    if !feed.request(json!({"op":"identity"})) {
        if interactive {
            platform::start_error();
        }
        return false;
    }
    if options.smoke {
        eprintln!("Desktop check: starting the native platform.");
    }
    let app = gpui_platform::application().with_quit_mode(QuitMode::Explicit);
    if options.smoke {
        eprintln!("Desktop check: native platform ready.");
    }
    let reopen = tx.clone();
    app.on_reopen(move |_| {
        let _ = reopen.try_send(Action::Open);
    });
    #[cfg(target_os = "macos")]
    platform::prepare(tx.clone());
    let ok = Rc::new(Cell::new(false));
    let end = ok.clone();
    if options.smoke {
        eprintln!("Desktop check: entering the application event loop.");
    }
    app.run(move |app| {
        if options.smoke {
            eprintln!("Desktop check: application launched.");
        }
        let close = tx.clone();
        app.on_window_closed(move |_, id| {
            let _ = close.try_send(Action::Closed(id));
        })
        .detach();
        app.spawn(async move |cx| {
            let outcome = manage(cx, options, feed, tx, rx).await;
            if !outcome && interactive {
                platform::start_error();
            }
            end.set(outcome);
            cx.update(|app| app.quit());
        })
        .detach()
    });
    ok.get()
}

async fn manage(
    cx: &mut AsyncApp,
    opts: Options,
    source: Worker,
    tx: Sender<Action>,
    rx: async_channel::Receiver<Action>,
) -> bool {
    let Ok(data) = source.replies.recv().await else {
        return false;
    };
    let Some(key) = data["value"]
        .as_str()
        .filter(|v| v.len() == 64 && v.bytes().all(|b| b.is_ascii_hexdigit()))
    else {
        return false;
    };
    if opts.smoke {
        eprintln!("Desktop check: profile identity received.");
    }
    let mut opts = opts;
    opts.identity = key.to_owned();
    let native = match platform::Native::new(key, tx.clone()) {
        Ok(Some(own)) => own,
        // A lab guest deliberately activates an existing fixture window.
        // Package acceptance, in contrast, must actually render its own window.
        #[cfg(feature = "lab")]
        Ok(None) if opts.lab.is_some() => return true,
        Ok(None) => return !opts.smoke,
        Err(()) => return false,
    };
    let panel = Panel {
        tx: tx.clone(),
        status: Status::default(),
        supported: Capability::default(),
        denied: false,
        gap: false,
        suspended: false,
        multiple: false,
    };
    let mut shell = Shell {
        #[cfg(windows)]
        empty: None,
        native,
        source,
        stop: shutdown::Control::default(),
        hub: Hub::new(opts.clone()),
        opts,
        panel,
        profile: String::new(),
        sequence: 0,
        notice: None,
        view: None,
        windows: Vec::new(),
        instance: 0,
        cycle: 0,
        busy: false,
        online: false,
        retry: Vec::new(),
        restart_pending: false,
        request: None,
        pending: None,
        #[cfg(feature = "lab")]
        runs: 0,
    };
    // Show an immediately closable local surface while the owner authenticates.
    // The workspace cannot sync until the indicator has confirmed the profile.
    if shell.opts.smoke {
        eprintln!("Desktop check: profile claimed, requesting initial state.");
        if !shell.source.request(json!({"op":"pulse","allow":false})) {
            return false;
        }
        let initial = shell.source.replies.recv().await.ok();
        eprintln!("Desktop check: applying initial menu state.");
        shell.reply(initial, cx);
        eprintln!("Desktop check: opening the task window.");
    } else {
        shell.transmit(json!({"op":"pulse","allow":false}), cx);
    }
    if !shell.reveal(cx, None).await {
        return false;
    }
    if !shell.opts.smoke
        && let Some(view) = shell.view
    {
        shell.retry.push(view.window_id());
    }
    #[cfg(all(feature = "portable", not(feature = "lab")))]
    if shell.opts.smoke {
        // Exercise the real activation path, panel, shared window worker and close event.
        let Some(view) = shell.view else { return false };
        eprintln!("Desktop check: loading the saved draft.");
        if !shell.online || !verify_portable_window(view, cx).await {
            return false;
        }
        eprintln!("Desktop check: closing the window.");
        if view.update(cx, |_, w, _| w.remove_window()).is_err() {
            return false;
        }
        while let Ok(event) = rx.recv().await {
            let closed = matches!(event, Action::Closed(id) if id == view.window_id());
            let running = shell.dispatch(event, cx).await;
            if closed {
                return shell.windows.is_empty() && running == shell.panel.supported.tray;
            }
            if !running {
                return false;
            }
        }
        return false;
    }
    let windows = tx.clone();
    cx.spawn(async move |cx| {
        loop {
            cx.background_executor()
                .timer(Duration::from_millis(900))
                .await;
            if windows.send(Action::Refresh).await.is_err() {
                break;
            }
        }
    })
    .detach();
    let tick = tx.clone();
    cx.spawn(async move |cx| {
        loop {
            cx.background_executor()
                .timer(Duration::from_millis(3000))
                .await;
            if tick.send(Action::Tick).await.is_err() {
                break;
            }
        }
    })
    .detach();
    #[cfg(feature = "lab")]
    if shell.opts.smoke {
        // This path is accepted only with the isolated fixture server.
        if !shell.online {
            return false;
        }
        shell.panel.emit(Action::Test("begin".to_string()));
    }
    while let Ok(a) = rx.recv().await {
        if !shell.dispatch(a, cx).await {
            break;
        }
    }
    #[cfg(feature = "lab")]
    if shell.opts.smoke {
        return shell.runs == u32::MAX;
    }
    true
}

#[cfg(all(feature = "portable", not(feature = "lab")))]
async fn verify_portable_window(handle: WindowHandle<Desktop>, cx: &mut AsyncApp) -> bool {
    let start = std::time::Instant::now();
    let raw = AnyWindowHandle::from(handle);
    let frame = std::rc::Rc::new(std::cell::Cell::new(false));
    let mut requested = false;
    let _ = raw.update(cx, |_, w, _| w.resize(size(px(1180.), px(800.))));
    while start.elapsed() < Duration::from_secs(15) {
        cx.background_executor()
            .timer(Duration::from_millis(32))
            .await;
        let Ok((ready, lost)) = handle.update(cx, |state, w, cx| {
            let editor = state.editor.read(cx);
            (
                state.draft_loaded
                    && editor.enabled
                    && editor.focus.is_focused(w)
                    && editor.value == "Сравни с прошлой неделей"
                    && state.task["goal"] == "Подготовить отчёт о продажах",
                state.offline,
            )
        }) else {
            break;
        };
        if lost {
            break;
        }
        if ready && frame.get() {
            return true;
        }
        if ready && !requested {
            let ack = frame.clone();
            requested = raw
                .update(cx, |_, w, cx| {
                    if !w.is_visible() || w.viewport_size().width <= px(400.) {
                        return false;
                    }
                    w.draw(cx).clear(cx);
                    // A draw alone builds the scene without exercising presentation.
                    // Keep the native window open through the next two frame callbacks.
                    w.on_next_frame(move |w, _| {
                        w.on_next_frame(move |w, _| ack.set(w.is_visible()));
                        w.refresh();
                    });
                    w.refresh();
                    true
                })
                .unwrap_or(false);
        }
    }
    false
}

#[cfg(feature = "lab")]
impl Shell {
    async fn exercise(&mut self, name: &str, cx: &mut AsyncApp) -> bool {
        match self.scenario(name, cx).await {
            Ok(b) => b,
            Err(error) => {
                eprintln!("Shell error: {error}");
                false
            }
        }
    }

    fn test_windows(&mut self, step: &str, cx: &mut AsyncApp) -> Result<Value, &'static str> {
        use crate::workspace::lab;
        let mut info = Vec::new();
        let mut active = Value::Null;
        for &handle in &self.windows {
            let item = lab::window_info(handle, cx)?;
            if self
                .view
                .is_some_and(|h| h.window_id() == handle.window_id())
            {
                active = item["number"].clone();
            }
            info.push(item);
        }
        match step {
            "list" => return Ok(json!({"active":active,"windows":info})),
            "measure" => (),
            "new" => self.panel.emit(Action::New(None)),
            "exit" => self.panel.emit(Action::Exit),
            _ => {
                let (index, op) = step.split_once('-').ok_or("lab argument")?;
                let n: u64 = index.parse().map_err(|_| "lab window index")?;
                let index = info
                    .iter()
                    .position(|row| row["number"] == n)
                    .ok_or("lab window missing")?;
                let handle = self.windows[index];
                match op {
                    "activate" => self.panel.emit(Action::Activated(handle.window_id())),
                    "close" => {
                        #[cfg(windows)]
                        self.panel.emit(Action::Park(handle.window_id(), None));
                        #[cfg(not(windows))]
                        handle
                            .update(cx, |_, w, _| w.remove_window())
                            .map_err(|_| "close")?;
                    }
                    "notice" => {
                        // Exercise the same opaque dispatch path, without requesting OS permissions.
                        let (key, event) = handle
                            .update(cx, |d, _, _| {
                                (d.task["id"].clone(), d.task["event"].clone())
                            })
                            .map_err(|_| "notice origin")?;
                        if !event.is_string() {
                            return Err("unavailable lab event");
                        }
                        self.sequence += 1;
                        self.notice = Some((
                            self.sequence,
                            json!({"op":"notification","profile":self.profile,
                            "id":key,"event":event}),
                        ));
                        self.panel.emit(Action::Notice(self.sequence));
                    }
                    _ => {
                        lab::window_step(handle, cx, op, self.opts.lab.as_ref().ok_or("lab path")?)?
                    }
                }
            }
        }
        Ok(Value::Null)
    }

    async fn scenario(&mut self, name: &str, cx: &mut AsyncApp) -> Result<bool, &'static str> {
        let folder = self.opts.lab.clone().ok_or("lab")?;
        if name == "begin" {
            if !self.panel.supported.tray {
                return Err("tray unavailable");
            }
            let view = self.view.ok_or("window")?;
            self.test_ready(view, cx).await?;
            std::fs::write(
                folder.join("ready"),
                format!("{}", self.panel.supported.shortcut),
            )
            .map_err(|_| "ready")?;
            let tx = self.panel.tx.clone();
            let period = match self.opts.scenario.as_str() {
                "quiet" | "background" => 1000,
                "windows" => 16,
                "cycles" => 18,
                _ => 75,
            };
            cx.spawn(async move |cx| {
                for _ in 0..(2_900_000 / period) {
                    cx.background_executor()
                        .timer(Duration::from_millis(period))
                        .await;
                    let command = folder.join("command");
                    if let Ok(msg) = std::fs::read_to_string(&command)
                        && !msg.is_empty()
                    {
                        if std::fs::remove_file(&command).is_err() {
                            continue;
                        }
                        let quiet = msg == "mw-measure";
                        if tx.send(Action::Test(msg)).await.is_err() {
                            return;
                        }
                        if quiet {
                            // Exclude the lab command file poller from the short idle sample.
                            cx.background_executor()
                                .timer(Duration::from_millis(13_200))
                                .await;
                        }
                    }
                    if tx.is_closed() {
                        return;
                    }
                }
                let _ = tx.send(Action::Test("timeout".into())).await;
            })
            .detach();
            return Ok(true);
        }
        let mut info = Value::Null;
        match name {
            "close" => {
                let view = self.view.ok_or("window")?;
                #[cfg(windows)]
                self.panel.emit(Action::Park(view.window_id(), None));
                #[cfg(not(windows))]
                view.update(cx, |_, w, _| w.remove_window())
                    .map_err(|_| "close")?;
            }
            "show" => {
                let begin = std::time::Instant::now();
                if !self.reveal(cx, None).await {
                    return Err("reopen");
                }
                self.test_ready(self.view.ok_or("view")?, cx).await?;
                info = json!({"seconds":begin.elapsed().as_secs_f64()});
                self.runs += 1;
            }
            "pulse" => self.poll(cx),
            "toggle" => self.toggle("notifications", cx),
            "keys" => self.toggle("shortcut", cx),
            #[cfg(windows)]
            "suspend" | "resume" => platform::test_event(name == "resume"),
            #[cfg(windows)]
            "display" => platform::test_display(),
            #[cfg(target_os = "macos")]
            "suspend" => self.panel.emit(Action::Suspend),
            #[cfg(target_os = "macos")]
            "resume" => self.panel.emit(Action::Resume),
            #[cfg(not(target_os = "linux"))]
            "hotkey" => platform::test_hotkey(),
            "refresh" => self.panel.emit(Action::ShellReset),
            #[cfg(not(target_os = "linux"))]
            "toast" => platform::test_notice(),
            "inspect" => {
                if let Some(view) = self.view {
                    info=view.update(cx,|d,_,cx|json!({"loaded":d.draft_loaded,
                        "text":d.editor.read(cx).value,"id":d.task["id"],"question":d.task["question"]["id"],
                        "offline":d.offline})).map_err(|_|"inspect")?;
                }
            }
            "quit" => {
                self.runs = u32::MAX;
                self.panel.emit(Action::Exit);
            }
            _ if self.opts.scenario == "windows" && name.starts_with("mw-") => {
                info = self.test_windows(&name[3..], cx)?;
            }
            _ => return Err("unknown lab command"),
        }
        let value = json!({"name":name,"info":info,"view":self.view.is_some(),"online":self.online,
            "shortcut":self.panel.supported.shortcut,"tray":self.panel.supported.tray,"counts":self.panel.status.counts,
            "notice":self.notice.is_some(),"enabled":self.panel.status.notify,"suspended":self.panel.suspended});
        std::fs::write(folder.join("result.tmp"), value.to_string()).map_err(|_| "test result")?;
        std::fs::rename(folder.join("result.tmp"), folder.join("result.json"))
            .map_err(|_| "ack")?;
        Ok(true)
    }

    async fn test_ready(
        &self,
        view: WindowHandle<Desktop>,
        cx: &mut AsyncApp,
    ) -> Result<(), &'static str> {
        for _ in 0..350 {
            if view
                .update(cx, |state, w, cx| {
                    state.draft_loaded
                        && state.editor.read(cx).enabled
                        && state.editor.read(cx).focus.is_focused(w)
                })
                .map_err(|_| "lost")?
            {
                AnyWindowHandle::from(view)
                    .update(cx, |_, w, cx| w.draw(cx).clear(cx))
                    .map_err(|_| "draw")?;
                return Ok(());
            }
            cx.background_executor()
                .timer(Duration::from_millis(30))
                .await
        }
        Err("no editor")
    }
}
