use crate::{
    editor::{Edit, Editor},
    indicator::{StopCommand, StopScreen},
    ipc::{Options, Worker},
    report,
};
use gpui::{prelude::*, *};
use serde_json::{Value, json};
use std::time::Duration;

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}
fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn number(v: &Value) -> u64 {
    v.as_u64().unwrap_or(0)
}
fn short(s: &str, n: usize) -> String {
    let mut chars = s.split_whitespace().collect::<Vec<_>>().join(" ");
    if let Some((idx, _)) = chars.char_indices().nth(n) {
        chars.truncate(idx);
        chars.push('…');
    }
    chars
}

#[cfg(feature = "lab")]
#[path = "lab.rs"]
pub mod lab;
#[path = "render.rs"]
mod render;
#[path = "windows.rs"]
mod windows;
use windows::WindowView;

/// One user action can wait for an in-flight read or draft write. It belongs
/// to the original target and is discarded on any error or identity change.
struct Intent {
    action: Value,
    address: String,
    revision: Value,
}

pub struct Desktop {
    pub options: Options,
    #[cfg(feature = "lab")]
    lab_rail: ScrollHandle,
    worker: Worker,
    view: WindowView,
    pub editor: Entity<Editor>,
    words: Value,
    settings: Value,
    cards: Vec<Value>,
    projects: Vec<Value>,
    counts: Value,
    pub task: Value,
    events: Vec<Value>,
    event_total: u64,
    show_events: bool,
    event_page: Option<Vec<Value>>,
    result: Vec<report::Block>,
    inbox: Option<Vec<Value>>,
    more: bool,
    more_inbox: bool,
    offset: usize,
    pub address: String,
    draft_revision: u64,
    draft_allowed: bool,
    pub draft_loaded: bool,
    pub dirty: bool,
    answers: Vec<Value>,
    part: usize,
    pending: String,
    error: String,
    notice: String,
    pub offline: bool,
    conflict: bool,
    pending_activation: bool,
    close_guard: bool,
    shutdown: StopScreen,
    stop_generation: u64,
    panel: bool,
    hide_panel: bool,
    scale_menu: bool,
    autosave: u64,
    last_save: std::time::Instant,
    deferred: Option<Intent>,
    abandon: Option<Value>,
    review_receipt: bool,
    check_recipient: bool,
    resolving: bool,
    more_events: bool,
    link: Option<String>,
    system: Option<crate::indicator::Panel>,
    system_menu: bool,
    event_intent: Option<Value>,
    quit_after: bool,
    records: Option<Value>,
    workspace_focus: FocusHandle,
    record_focus: FocusHandle,
    erase: bool,
}

impl Desktop {
    pub fn new(opts: Options, worker: Worker, w: &mut Window, cx: &mut Context<Self>) -> Self {
        let editor = cx.new(|cx| Editor::new(cx));
        let instance = Self {
            worker,
            view: WindowView::new(cx),
            options: opts,
            #[cfg(feature = "lab")]
            lab_rail: ScrollHandle::new(),
            editor,
            settings: Value::Null,
            words: Value::Null,
            task: Value::Null,
            counts: Value::Null,
            cards: vec![],
            projects: vec![],
            events: vec![],
            event_total: 0,
            show_events: false,
            event_page: None,
            result: vec![],
            inbox: None,
            more: false,
            more_inbox: false,
            offset: 0,
            address: String::new(),
            draft_revision: 0,
            draft_allowed: false,
            draft_loaded: false,
            dirty: false,
            answers: vec![],
            part: 0,
            pending: String::new(),
            error: String::new(),
            notice: String::new(),
            offline: false,
            conflict: false,
            pending_activation: false,
            close_guard: false,
            shutdown: StopScreen::Hidden,
            stop_generation: 0,
            panel: false,
            hide_panel: false,
            scale_menu: false,
            autosave: 0,
            last_save: std::time::Instant::now(),
            deferred: None,
            abandon: None,
            review_receipt: false,
            check_recipient: false,
            resolving: false,
            more_events: false,
            link: None,
            system: None,
            system_menu: false,
            event_intent: None,
            quit_after: false,
            records: None,
            workspace_focus: cx.focus_handle(),
            record_focus: cx.focus_handle().tab_stop(true),
            erase: false,
        };
        // An empty profile has no editor to receive the first Tab key.
        w.focus(&instance.workspace_focus, cx);
        cx.subscribe_in(&instance.editor, w, |this, _, event, w, cx| match event {
            Edit::Changed => this.edited(w, cx),
            Edit::Submit => this.submit(w, cx),
            Edit::TooLong => {
                this.error = "error_input".into();
                cx.notify();
            }
        })
        .detach();
        cx.subscribe_in(&instance.view.query, w, |_, _, _, _, cx| cx.notify())
            .detach();
        cx.observe_window_activation(w, |this, w, cx| {
            if w.is_window_active()
                && let Some(s) = &this.system
            {
                s.emit(crate::indicator::Action::Activated(
                    w.window_handle().window_id(),
                ));
            }
            if w.is_window_active() && !this.offline && !this.words.is_null() {
                this.pending_activation = true;
                this.refresh(w, cx)
            }
        })
        .detach();
        let weak = cx.weak_entity();
        w.on_window_should_close(cx, move |window, app| {
            weak.update(app, |state, cx| state.should_close(window, cx))
                .unwrap_or(true)
        });
        let handle = w.window_handle().downcast::<Self>().unwrap();
        let owner = cx.entity_id();
        cx.spawn_in(w, async move |_, cx| {
            loop {
                let Ok(delay) = handle.update(cx, |this, w, cx| {
                    if cx.entity_id() != owner {
                        return 0;
                    }
                    if this.words.is_null()
                        || (this.options.smoke || w.is_visible())
                            && !this.system.as_ref().is_some_and(|s| s.suspended)
                    {
                        this.refresh(w, cx);
                    }
                    if this.worker.shared() {
                        return 0;
                    }
                    if matches!(text(&this.task["state"]), "running" | "queued") {
                        900
                    } else {
                        3800
                    }
                }) else {
                    break;
                };
                if delay == 0 {
                    break;
                }
                cx.background_executor()
                    .timer(Duration::from_millis(delay))
                    .await;
            }
        })
        .detach();
        instance
    }

    pub fn protected_input(&self, cx: &Context<Self>) -> bool {
        self.unsaved()
            || self.editor.read(cx).composing()
            || self.deferred.is_some()
            || self.abandon.is_some()
            || self.close_guard
            || self.resolving
            || self.view.other_draft.is_some()
            || self.conflict
            || matches!(
                self.pending.as_str(),
                "draft" | "select" | "window-go" | "compose" | "notification"
            )
    }

    pub fn stop_screen(
        &mut self,
        screen: StopScreen,
        generation: u64,
        w: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if self.shutdown.hidden() && screen.hidden() {
            return;
        }
        self.shutdown = screen;
        self.stop_generation = generation;
        self.system_menu = false;
        self.scale_menu = false;
        self.panel = false;
        if !self.editor.read(cx).composing() {
            w.focus(&self.workspace_focus, cx);
        }
        self.update_editor(cx);
        cx.notify();
    }

    fn should_close(&mut self, w: &mut Window, cx: &mut Context<Self>) -> bool {
        if self.shutdown.committed() && !self.protected_input(cx) {
            // Exiting the view never resubmits a decision or restarts the service.
            return true;
        }
        if self.unsaved() || self.editor.read(cx).composing() {
            self.warn_before_close(false, w, cx);
            return false;
        }
        !self.park(w, false)
    }

    fn warn_before_close(&mut self, exiting: bool, w: &Window, cx: &mut Context<Self>) {
        // A draft warning must remain visible even if the user closed a stop preview.
        if !self.shutdown.hidden() && !self.shutdown.committed() {
            if let Some(panel) = &self.system {
                panel.emit(crate::indicator::Action::Stop(
                    w.window_handle().window_id(),
                    StopCommand::Cancel,
                    self.stop_generation,
                ));
            }
            self.shutdown = StopScreen::Hidden;
            self.update_editor(cx);
        }
        self.close_guard = true;
        self.records = None;
        self.quit_after = exiting;
        self.panel = false;
        self.system_menu = false;
        self.scale_menu = false;
        self.resolving = false;
        self.abandon = None;
        self.link = None;
        cx.notify();
    }

    #[cfg(windows)]
    pub fn allow_park(&mut self, discard: Option<u64>, w: &Window, cx: &mut Context<Self>) -> bool {
        if discard == Some(self.autosave) && self.close_guard && !self.sending() {
            return true;
        }
        if self.unsaved() || self.editor.read(cx).composing() {
            self.warn_before_close(false, w, cx);
            return false;
        }
        true
    }

    fn park(&self, _window: &Window, _discard: bool) -> bool {
        #[cfg(windows)]
        if let Some(panel) = self.system.as_ref().filter(|s| s.supported.tray) {
            return panel
                .tx
                .try_send(crate::indicator::Action::Park(
                    _window.window_handle().window_id(),
                    _discard.then_some(self.autosave),
                ))
                .is_ok();
        }
        false
    }

    pub fn attach(
        &mut self,
        panel: crate::indicator::Panel,
        intent: Option<Value>,
        connecting: bool,
    ) {
        self.system = Some(panel);
        if connecting {
            self.offline = true;
            self.error = "desktopLoading".into();
        }
        match intent {
            Some(data) if data["op"] == "new-window" => {
                self.view.initial = Some(data["target"].clone());
            }
            Some(data) => {
                self.view.initial = Some(Value::Null);
                self.event_intent = Some(data);
            }
            None => {}
        }
    }

    pub fn panel_update(&mut self, panel: crate::indicator::Panel, cx: &mut Context<Self>) {
        let changed = self.system.as_ref().is_none_or(|s| {
            s.status != panel.status
                || s.multiple != panel.multiple
                || s.supported != panel.supported
                || s.gap != panel.gap
                || s.denied != panel.denied
                || s.suspended != panel.suspended
        });
        if changed {
            self.system = Some(panel);
            cx.notify()
        }
    }

    pub fn show_event(&mut self, intent: Option<Value>, w: &mut Window, cx: &mut Context<Self>) {
        if let Some(mut target) = intent {
            let protected = self.unsaved()
                || self.conflict
                || self.close_guard
                || self.records.is_some()
                || self.abandon.is_some()
                || self.editor.read(cx).composing();
            if target["op"] == "notification"
                && self.task["id"].is_string()
                && target["id"] == self.task["id"]
                && self.task["preview"] != true
                && self.task["coordinator"] != true
            {
                target["keep"] = json!(true);
                self.event_intent = Some(target);
            } else if protected && target["op"] == "notification" && self.view.live() {
                self.view.alternative = Some(target);
                cx.notify();
            } else {
                self.event_intent = Some(target);
            }
        }
        if !self.offline {
            self.pending_activation = true;
            self.refresh(w, cx);
        }
    }

    pub fn confirm_exit(&mut self, w: &mut Window, cx: &mut Context<Self>) -> bool {
        if self.unsaved() || self.editor.read(cx).composing() {
            self.warn_before_close(true, w, cx);
            w.activate_window();
            cx.notify();
            return true;
        }
        false
    }

    fn sending(&self) -> bool {
        matches!(self.pending.as_str(), "send" | "remove")
            || self
                .deferred
                .as_ref()
                .is_some_and(|i| i.action["op"] == "send")
    }

    fn unsaved(&self) -> bool {
        self.dirty
            || (self.conflict && self.view.typed_here)
            || self.pending == "save"
            || self.sending()
    }

    fn word(&self, key: &str) -> String {
        self.words[key]
            .as_str()
            .unwrap_or(match key {
                "desktopOffline" => "Нет связи со службой / Service unavailable",
                "desktopReconnect" => "Подключиться снова / Reconnect",
                "desktopLoading" => "Подключаемся… / Connecting…",
                "trayClose" => "Закрыть окно / Close window",
                "trayQuit" => "Выйти из Desktop / Exit Desktop",
                "serviceRetry" => {
                    "Проверьте, запущена ли другая версия. / Check for another running version."
                }
                "back" => "Вернуться / Go back",
                _ => "—",
            })
            .to_owned()
    }
    fn scale(&self) -> f32 {
        number(&self.settings["scale"]).clamp(100, 150) as f32 / 100.
    }
    fn prompt(&self) -> String {
        self.word(if !self.answers.is_empty() {
            "answerHint"
        } else if self.task["state"] == "new" {
            "compose"
        } else {
            "continue"
        })
    }
    fn edits_allowed(&self) -> bool {
        self.shutdown.hidden()
            && self.draft_loaded
            && !self.conflict
            && self.records.is_none()
            && !matches!(self.pending.as_str(), "send" | "remove-preview" | "remove")
            && self.deferred.is_none()
            && self.abandon.is_none()
            && !self.task.is_null()
            && self.task["released"] != true
            && self.task["exerciseKind"].is_null()
            && self.task["state"] != "cancelled"
            && self.task["question"]["auto"] != true
            && !matches!(
                self.pending.as_str(),
                "select" | "window-go" | "compose" | "draft" | "resolve" | "notification"
            )
    }

    fn update_editor(&self, cx: &mut Context<Self>) {
        let scale = self.scale();
        let hint = self.prompt();
        let enabled = self.edits_allowed();
        let editor = self.editor.read(cx);
        if editor.enabled != enabled || editor.hint != hint || editor.scale != scale {
            self.editor.update(cx, |ed, cx| {
                ed.enabled = enabled;
                ed.hint = hint;
                ed.scale = scale;
                cx.notify();
            });
        }
    }

    fn payload(&self, op: &str) -> Value {
        json!({"op":op,"address":self.address,"revision":self.task["revision"],
               "draftRevision":self.draft_revision,"recipientStamp":self.task["recipientStamp"]})
    }

    fn refresh(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        if !self.shutdown.hidden()
            || self.offline
            || !self.pending.is_empty()
            || self.records.is_some()
        {
            return;
        }
        let force = self.pending_activation;
        self.pending_activation = false;
        self.request(json!({"op":"sync","force":force}), w, cx);
    }

    fn defer(&mut self, action: Value, cx: &mut Context<Self>) {
        if self.deferred.is_none() {
            self.deferred = Some(Intent {
                action,
                address: self.address.clone(),
                revision: self.task["revision"].clone(),
            });
            self.notice = "waiting".into();
            self.update_editor(cx);
            cx.notify();
        }
    }

    fn after_reply(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        if !self.pending.is_empty() || self.offline || self.records.is_some() {
            return;
        }
        if self.pending_activation {
            self.refresh(w, cx);
            return;
        }
        let Some(intent) = self.deferred.take() else {
            if let Some(mut action) = self.event_intent.take() {
                if action["keep"] == true {
                    self.request(action, w, cx);
                    return;
                }
                if self.conflict
                    || self.close_guard
                    || self.abandon.is_some()
                    || self.editor.read(cx).composing()
                {
                    action = json!({"op":"attention","offset":0});
                }
                self.do_action(&action, w, cx)
            }
            return;
        };
        self.notice.clear();
        self.update_editor(cx);
        if self.address != intent.address
            || self.conflict
            || intent.action["op"] == "send" && intent.revision != self.task["revision"]
        {
            if !self.conflict {
                self.error = "error_stale".into();
            }
            cx.notify();
            return;
        }
        self.do_action(&intent.action, w, cx)
    }

    fn request(&mut self, mut data: Value, w: &mut Window, cx: &mut Context<Self>) {
        if !self.pending.is_empty() || self.offline {
            return;
        }
        self.pending = text(&data["op"]).to_owned();
        if self.pending == "sync" {
            data["expectedProfile"] = json!(self.options.profile);
            if let Some(target) = &self.view.initial {
                if target.is_null() {
                    data["blank"] = json!(true);
                } else {
                    data["target"] = target.clone();
                }
            }
        } else {
            self.update_editor(cx);
            cx.notify();
        }
        if !self.worker.request(data.clone()) {
            self.lost(cx);
            return;
        }
        let owner = cx.entity_id();
        let replies = self.worker.replies.clone();
        let handle = w.window_handle().downcast::<Self>().unwrap();
        cx.spawn_in(w, async move |_, cx| {
            let response = replies.recv().await;
            let _ = handle.update(cx, |this, w, cx| match response {
                _ if cx.entity_id() != owner => (),
                Ok(reply) => {
                    let synced = data["op"] == "sync" && reply["ok"] == true;
                    this.receive(data, reply, w, cx);
                    this.after_reply(w, cx);
                    // A long typing burst must neither starve incoming events
                    // nor defeat the quiet-period autosave indefinitely.
                    if synced
                        && this.pending.is_empty()
                        && this.edits_allowed()
                        && this.dirty
                        && this.draft_allowed
                        && !this.offline
                        && this.last_save.elapsed() >= Duration::from_secs(2)
                        && !this.editor.read(cx).composing()
                    {
                        this.save(w, cx)
                    }
                }
                Err(_) => this.lost(cx),
            });
        })
        .detach();
    }

    fn lost(&mut self, cx: &mut Context<Self>) {
        self.offline = true;
        self.deferred = None;
        self.abandon = None;
        self.resolving = false;
        self.panel = false;
        self.records = None;
        if self.pending == "remove" {
            self.error = "removeLost".into()
        } else if self.pending == "send" {
            self.conflict = true;
            self.error = "desktopUnknown".into();
        } else {
            self.error = "desktopOffline".into();
        }
        self.pending.clear();
        self.update_editor(cx);
        cx.notify();
    }

    fn receive(
        &mut self,
        request: Value,
        mut reply: Value,
        w: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let sent = std::mem::take(&mut self.pending);
        if reply["ok"] != true {
            self.deferred = None;
            self.panel = false;
            self.notice.clear();
            let code = text(&reply["error"]);
            if sent == "shown" {
                self.pending_activation = true;
                return;
            }
            if sent == "compare" {
                self.view.detached = true;
                self.error = "windowTargetGone".into();
                cx.notify();
                return;
            }
            if !reply["draft"].is_null() {
                self.draft_revision = number(&reply["draft"]["revision"]);
            }
            let was_edit = sent == "save" || sent == "send";
            self.conflict |= was_edit && matches!(code, "stale" | "windowTarget");
            if was_edit && code == "windowTarget" {
                self.view.detached = true;
                self.pending_activation = true;
            }
            self.error = if self.conflict {
                "desktopConflict".into()
            } else if code == "web" {
                "desktopOther".into()
            } else if sent == "save" {
                self.conflict = true;
                "draftFailed".into()
            } else if self.words.get(format!("error_{code}")).is_some() {
                format!("error_{code}")
            } else {
                "error_operation".into()
            };
            if matches!(sent.as_str(), "remove" | "remove-preview" | "earlier-stage") {
                self.records = None;
                self.erase = false;
                self.pending_activation = true;
                self.error = "error_stale".into();
            }
            if sent == "sync" {
                self.lost(cx);
            }
            if sent == "send" && code == "stale" {
                self.pending_activation = true;
            }
            self.update_editor(cx);
            cx.notify();
            return;
        }
        let mut v = reply["value"].take();
        match sent.as_str() {
            "remove-preview" | "earlier-stage" => {
                let from = self
                    .records
                    .as_ref()
                    .is_some_and(|item| item["mode"] == "plan");
                v["fromPlan"] = json!(from);
                v["mode"] = json!(if sent == "earlier-stage" {
                    "previous"
                } else {
                    "remove"
                });
                self.erase = false;
                self.records = Some(v);
                w.focus(&self.record_focus, cx);
            }
            "remove" => {
                self.records = None;
                self.erase = false;
                self.inbox = None;
                self.event_page = None;
                self.notice = if v["node"] == "" {
                    "removeDone".into()
                } else {
                    "removeStageDone".into()
                };
                if v["cleanupWarning"] == true {
                    self.error = "removeWarning".into()
                }
                self.pending_activation = true;
                self.panel = false;
                self.hide_panel = false;
            }
            "shown" => {
                self.task["event"] = Value::Null;
            }
            "compare" => {
                if v["address"] == self.address {
                    self.view.other_draft = Some(v);
                }
            }
            "project-items" => {
                self.view.project.extend_from_slice(list(&v["items"]));
                self.view.more = v["more"] == true;
            }
            "notification" if v["focused"] == true => {}
            "notification" if v["inbox"].is_object() => {
                self.inbox = Some(list(&v["inbox"]["items"]).to_vec());
                self.more_inbox = v["inbox"]["more"] == true;
                self.panel = true;
                self.hide_panel = false;
            }
            "sync" | "settings" | "select" | "window-go" | "compose" | "notification" => {
                if v["idle"] == true {
                    if self.pending_activation {
                        self.refresh(w, cx)
                    }
                    return;
                }
                if let Some(identity) = v["profile"].as_str() {
                    if !self.options.profile.is_empty() && self.options.profile != identity {
                        self.lost(cx);
                        return;
                    }
                    self.options.profile = identity.to_owned();
                }
                let reset = v["reset"] == true;
                self.settings = v["settings"].take();
                if let Some(words) = v.get_mut("words") {
                    self.words = words.take()
                }
                self.projects = list(&v["projects"]).to_vec();
                self.counts = v["counts"].take();
                if v["tasks"].is_array() {
                    self.cards = list(&v["tasks"]).to_vec();
                    self.more = v["more"] == true;
                    self.offset = self.cards.len();
                }
                let next = v["current"].take();
                let address = text(&next["address"]).to_owned();
                let switched = address != self.address;
                let navigating = matches!(
                    sent.as_str(),
                    "select" | "window-go" | "compose" | "notification"
                );
                if navigating {
                    self.panel = false;
                    self.inbox = None;
                }
                if switched
                    && !navigating
                    && (self.dirty
                        || self.conflict
                        || self.view.typed_here
                            && self.task["question"].is_object()
                            && !self.body(cx).is_empty())
                {
                    self.dirty = true;
                    self.conflict = true;
                    self.view.detached = true;
                    self.view.other_draft = None;
                    self.error = if v["unavailable"] == true {
                        "windowTargetGone".into()
                    } else if self.task["question"].is_object() {
                        "windowAnswerChanged".into()
                    } else {
                        "desktopConflict".into()
                    };
                    self.update_editor(cx);
                    cx.notify();
                    return;
                }
                self.take_view(&mut v, w, cx);
                if switched || next["result"] != self.task["result"] {
                    self.link = None;
                    self.result = report::parse(text(&next["result"]));
                }
                if reset {
                    self.event_page = None;
                    self.events.clear();
                }
                if switched {
                    self.show_events = false;
                    self.event_page = None;
                    self.event_total = 0;
                    self.more_events = false;
                }
                if let Some(total) = v["events"]["total"].as_u64() {
                    self.event_total = total;
                }
                self.events.extend_from_slice(list(&v["events"]["items"]));
                if self.events.len() > 120 {
                    self.events.drain(..self.events.len() - 120);
                }
                if !switched && self.task["recipientStamp"] != next["recipientStamp"] {
                    self.check_recipient = !self.body(cx).trim().is_empty();
                }
                self.task = next;
                self.address = address;
                self.draft_allowed = v["canDraft"] == true;
                if switched || navigating || !self.draft_loaded && !self.address.is_empty() {
                    self.view.typed_here = false;
                    self.view.detached = false;
                    self.view.other_draft = None;
                    self.view.alternative = None;
                    self.view.shown = None;
                    self.dirty = false;
                    self.conflict = false;
                    self.check_recipient = false;
                    self.review_receipt = false;
                    self.resolving = false;
                    self.abandon = None;
                    if self.error != "removeWarning" && v["unavailable"] != true {
                        self.error.clear();
                    }
                    if !self.notice.starts_with("remove") {
                        self.notice.clear();
                    }
                    self.answers.clear();
                    self.part = 0;
                    self.draft_loaded = false;
                    self.editor.update(cx, |e, cx| e.load(String::new(), cx));
                    if !self.address.is_empty() {
                        self.request(self.payload("draft"), w, cx);
                    }
                }
            }
            "draft" => {
                if v["address"] != self.address {
                    return self.lost(cx);
                }
                self.draft_revision = number(&v["revision"]);
                self.draft_loaded = true;
                let text_value = text(&v["body"]);
                let n = list(&self.task["question"]["items"]).len();
                let body = if n == 0 {
                    text_value.to_owned()
                } else {
                    self.answers = if text_value.is_empty() {
                        vec![json!({"text":"","choices":[]}); n]
                    } else {
                        serde_json::from_str::<Vec<Value>>(text_value).unwrap_or_default()
                    };
                    if self.answers.len() != n
                        || self
                            .answers
                            .iter()
                            .any(|a| !a["text"].is_string() || !a["choices"].is_array())
                    {
                        self.conflict = true;
                        self.error = "desktopConflict".into();
                        self.answers.clear();
                        text_value.to_owned()
                    } else {
                        text(&self.answers[0]["text"]).to_owned()
                    }
                };
                self.check_recipient = n == 0
                    && !body.trim().is_empty()
                    && !text(&self.task["recipientStamp"]).is_empty();
                self.review_receipt = v["unknown"] == true;
                if self.review_receipt {
                    self.conflict = true;
                    self.error = "desktopUnknown".into();
                }
                self.editor.update(cx, |e, cx| {
                    e.load(body, cx);
                    w.focus(&e.focus, cx);
                });
            }
            "resolve" => {
                self.review_receipt = false;
                self.resolving = false;
                self.dirty = false;
                self.conflict = false;
                self.error.clear();
                self.draft_loaded = false;
                self.request(self.payload("draft"), w, cx);
            }
            "save" => {
                self.draft_revision = number(&v["revision"]);
                if self.body(cx) == request["body"] && self.address == text(&request["address"]) {
                    self.dirty = false;
                    if self.conflict && !self.view.detached {
                        self.conflict = false;
                        self.error.clear();
                    }
                    self.notice = "draftStored".into();
                } else {
                    self.debounce(w, cx);
                }
            }
            "send" => {
                self.dirty = false;
                self.draft_loaded = false;
                self.address.clear();
                self.view.typed_here = false;
                self.error.clear();
                if v["conflict"] == true {
                    self.error = "desktopConflict".into();
                }
                self.editor.update(cx, |e, cx| e.load(String::new(), cx));
                if v["created"].is_string() {
                    self.request(
                        json!({"op":"select","id":v["created"],"created":true}),
                        w,
                        cx,
                    )
                } else {
                    self.request(json!({"op":"sync","force":true}), w, cx)
                }
            }
            "events" => {
                self.more_events = v["more"] == true;
                self.event_page = Some(list(&v["items"]).to_vec());
            }
            "attention" => {
                let mut items = if request["offset"] == 0 {
                    vec![]
                } else {
                    self.inbox.take().unwrap_or_default()
                };
                items.extend_from_slice(list(&v["items"]));
                self.inbox = Some(items);
                self.more_inbox = v["more"] == true;
                self.panel = true;
                self.hide_panel = false;
            }
            "tasks" => {
                self.offset += list(&v["items"]).len();
                self.cards.extend_from_slice(list(&v["items"]));
                self.more = v["more"] == true;
            }
            _ => {}
        }
        self.update_editor(cx);
        cx.notify();
    }

    fn body(&self, cx: &App) -> String {
        if self.answers.is_empty() {
            return self.editor.read(cx).value.clone();
        }
        if self
            .answers
            .iter()
            .all(|v| list(&v["choices"]).is_empty() && text(&v["text"]).is_empty())
        {
            String::new()
        } else {
            serde_json::to_string(&self.answers).unwrap_or_default()
        }
    }

    fn edited(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        if let Some(answer) = self.answers.get_mut(self.part) {
            answer["text"] = json!(self.editor.read(cx).value);
        }
        // Invalidate queued discard decisions even for local-only drafts and IME input.
        self.autosave += 1;
        self.view.typed_here = true;
        let changed = !self.dirty;
        self.dirty = true;
        self.notice.clear();
        if !self.conflict && !self.offline {
            self.error.clear();
        }
        if self.draft_allowed && !self.editor.read(cx).composing() {
            self.debounce(w, cx);
        }
        if changed {
            cx.notify();
        }
    }

    fn debounce(&mut self, w: &Window, cx: &mut Context<Self>) {
        self.autosave += 1;
        let stamp = self.autosave;
        let owner = cx.entity_id();
        let handle = w.window_handle().downcast::<Self>().unwrap();
        cx.spawn_in(w, async move |_, cx| {
            cx.background_executor()
                .timer(Duration::from_millis(330))
                .await;
            let _ = handle.update(cx, |this, w, cx| {
                if cx.entity_id() == owner
                    && this.autosave == stamp
                    && this.dirty
                    && this.draft_allowed
                    && !this.offline
                    && !this.conflict
                    && !this.editor.read(cx).composing()
                {
                    if this.pending.is_empty() {
                        this.save(w, cx);
                    } else if this.pending != "send" {
                        this.debounce(w, cx);
                    }
                }
            });
        })
        .detach();
    }

    fn save(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        let body = self.body(cx);
        if body.chars().count() > 64_000 {
            self.deferred = None;
            self.error = "draftFailed".into();
            self.update_editor(cx);
            cx.notify();
            return;
        }
        self.last_save = std::time::Instant::now();
        let mut data = self.payload("save");
        data["body"] = json!(body);
        self.request(data, w, cx);
    }

    fn submit(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        if !self.edits_allowed() || self.offline || self.editor.read(cx).composing() {
            return;
        }
        if self.task["state"] == "planning" || self.task["uncertain"] == true {
            self.error = "desktopOther".into();
            cx.notify();
            return;
        }
        let body = self.body(cx);
        if self.check_recipient && self.answers.is_empty() {
            self.check_recipient = false;
            self.error = "desktopRecipientChanged".into();
            cx.notify();
            return;
        }
        if self
            .answers
            .iter()
            .any(|a| list(&a["choices"]).is_empty() && text(&a["text"]).trim().is_empty())
        {
            self.error = "sendQuestion".into();
            cx.notify();
            return;
        }
        if body.trim().is_empty() {
            return;
        }
        if self.answers.is_empty() && body.chars().count() > 12_000
            || self
                .answers
                .iter()
                .any(|a| text(&a["text"]).chars().count() > 4000)
        {
            self.error = "error_input".into();
            cx.notify();
            return;
        }
        self.autosave += 1;
        if !self.pending.is_empty() || self.pending_activation {
            self.defer(json!({"op":"send"}), cx);
            self.after_reply(w, cx);
            return;
        }
        let mut data = self.payload("send");
        data["body"] = json!(body);
        self.request(data, w, cx)
    }

    fn choose(&mut self, index: usize, w: &mut Window, cx: &mut Context<Self>) {
        if !self.edits_allowed() {
            return;
        }
        let multi = self.task["question"]["items"][self.part]["multiSelect"] == true;
        if let Some(values) = self
            .answers
            .get_mut(self.part)
            .and_then(|v| v["choices"].as_array_mut())
        {
            if values.contains(&json!(index)) {
                values.retain(|v| v != index)
            } else {
                if !multi {
                    values.clear()
                }
                values.push(json!(index))
            }
            self.edited(w, cx);
            cx.notify();
        }
    }

    pub fn connection_failed(&mut self, cx: &mut Context<Self>) {
        if self.offline && !self.conflict {
            self.error = "desktopOffline".into();
        }
        cx.notify();
    }

    pub fn connected(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        if !self.pending.is_empty() || !self.offline {
            return;
        }
        self.worker = self.worker.renewed(self.options.clone());
        if self.view.live() {
            self.view.initial = Some(self.view.target.clone());
        }
        self.offline = false;
        self.pending_activation = true;
        if !self.conflict {
            self.error.clear()
        }
        self.refresh(w, cx);
        cx.notify();
    }

    fn do_action(&mut self, action: &Value, w: &mut Window, cx: &mut Context<Self>) {
        let op = text(&action["op"]);
        if op == "close-window" {
            if self.should_close(w, cx) {
                w.remove_window();
            }
            return;
        }
        let stop_command = match op {
            "stop-open" if !self.offline || !self.shutdown.hidden() => Some(StopCommand::Open),
            "stop-cancel" => Some(StopCommand::Cancel),
            "stop-confirm" => Some(StopCommand::Confirm),
            "stop-check" => Some(StopCommand::Check),
            _ => None,
        };
        if let Some(command) = stop_command {
            if let Some(panel) = &self.system {
                panel.emit(crate::indicator::Action::Stop(
                    w.window_handle().window_id(),
                    command,
                    action["generation"]
                        .as_u64()
                        .unwrap_or(self.stop_generation),
                ));
            }
            return;
        }
        if !self.shutdown.hidden() || self.window_action(action, w, cx) {
            return;
        }
        if self.records.is_some() {
            if !self.pending.is_empty() {
                return;
            }
            match op {
                "records-back" => {
                    let from_stage = self.records.as_ref().is_some_and(|v| v["fromPlan"] == true);
                    if from_stage && action["full"] != true {
                        self.records = Some(json!({"mode":"plan"}));
                        self.erase = false;
                        w.focus(&self.record_focus, cx);
                    } else {
                        self.records = None;
                        self.erase = false;
                        self.pending_activation = true;
                        self.update_editor(cx);
                        if !self.address.is_empty() {
                            let target = self.editor.read(cx).focus.clone();
                            w.focus(&target, cx)
                        }
                        self.refresh(w, cx);
                    }
                }
                "records-choice"
                    if self
                        .records
                        .as_ref()
                        .is_some_and(|item| item["historyChoice"] == true) =>
                {
                    self.erase = !self.erase;
                }
                "remove-preview" | "earlier-stage"
                    if self
                        .records
                        .as_ref()
                        .is_some_and(|item| item["mode"] == "plan") =>
                {
                    self.request(action.clone(), w, cx);
                }
                "records-confirm" => {
                    let Some(view) = self.records.as_ref() else {
                        return;
                    };
                    if !view["token"].is_string()
                        || view["token"] != action["token"]
                        || view["reason"] != ""
                        || self.unsaved()
                    {
                        return;
                    }
                    let choice = if view["historyChoice"] == true && !self.erase {
                        "keep"
                    } else {
                        "delete"
                    };
                    self.request(
                        json!({"op":"remove","id":view["id"],"node":view["node"],
                        "token":view["token"],"history":choice}),
                        w,
                        cx,
                    );
                }
                _ => {}
            }
            cx.notify();
            return;
        }
        if matches!(
            op,
            "select"
                | "window-go"
                | "studio"
                | "projects-browser"
                | "task-browser"
                | "project-items"
                | "remove-preview"
                | "records-plan"
                | "notification"
                | "compose"
                | "settings"
                | "events"
                | "attention"
                | "tasks"
                | "resolve"
                | "reload"
        ) && (!self.pending.is_empty() || self.pending_activation)
            && !self.offline
        {
            if matches!(
                self.pending.as_str(),
                "sync" | "shown" | "save" | "events" | "tasks" | "attention" | "settings"
            ) {
                self.defer(action.clone(), cx);
            }
            return;
        }
        match op {
            "sidebar" => {
                if self.narrow(w) {
                    self.panel = !self.panel
                } else {
                    self.hide_panel = !self.hide_panel
                }
            }
            "records-plan" | "remove-preview" => {
                if self.offline
                    || self.sending()
                    || self.editor.read(cx).composing()
                    || self.close_guard
                    || self.abandon.is_some()
                {
                    return;
                }
                if self.dirty && self.draft_allowed && !self.conflict {
                    self.defer(action.clone(), cx);
                    self.save(w, cx);
                    return;
                }
                if self.dirty || self.conflict || self.review_receipt {
                    self.panel = false;
                    self.error = "removeDraft".into();
                    cx.notify();
                    return;
                }
                self.system_menu = false;
                self.scale_menu = false;
                self.error.clear();
                if op == "records-plan" {
                    self.records = Some(json!({"mode":"plan"}));
                    w.focus(&self.record_focus, cx);
                    self.update_editor(cx);
                } else {
                    self.request(action.clone(), w, cx)
                }
            }
            "send" => self.submit(w, cx),
            "shell-opts" => {
                self.system_menu = !self.system_menu;
                self.scale_menu = false;
            }
            "shell-close" => self.system_menu = false,
            "shell-action" => {
                use crate::indicator::Action;
                if let Some(panel) = &self.system {
                    match text(&action["key"]) {
                        "shortcut" => panel.emit(Action::Toggle("shortcut")),
                        "notifications" => panel.emit(Action::Toggle("notifications")),
                        "tray" => panel.emit(Action::Toggle("tray")),
                        "quit" => panel.emit(Action::Exit),
                        _ => {}
                    }
                }
            }
            "close-no" => {
                self.close_guard = false;
                self.quit_after = false
            }
            "close-yes" => {
                if self.close_guard && !self.sending() {
                    if self.quit_after
                        && let Some(panel) = &self.system
                    {
                        panel.emit(crate::indicator::Action::Exit);
                    }
                    if self.quit_after || !self.park(w, true) {
                        w.remove_window();
                    }
                }
            }
            "resolve" => self.resolving = true,
            "resolve-no" => self.resolving = false,
            "resolve-yes" => {
                if self.review_receipt && self.resolving && self.pending.is_empty() {
                    self.resolving = false;
                    self.request(self.payload("resolve"), w, cx);
                }
            }
            "stay" => {
                self.abandon = None;
                self.update_editor(cx);
            }
            "abandon" => {
                if self.pending.is_empty()
                    && let Some(data) = self.abandon.take()
                {
                    self.request(data, w, cx);
                }
            }
            "copy" => {
                let body = if action["source"] == "draft" {
                    self.readable_draft(self.body(cx))
                } else {
                    text(&self.task["result"]).to_owned()
                };
                cx.write_to_clipboard(ClipboardItem::new_string(body));
                self.notice = "copied".into()
            }
            "choice" => self.choose(number(&action["index"]) as usize, w, cx),
            "part" => {
                let n = number(&action["index"]) as usize;
                if let Some(row) = self.answers.get(n) {
                    self.part = n;
                    let v = text(&row["text"]).to_owned();
                    self.editor.update(cx, |ed, cx| {
                        ed.load(v, cx);
                        w.focus(&ed.focus, cx);
                    });
                }
            }
            "hide-inbox" => self.inbox = None,
            "preview-link" => {
                let n = number(&action["index"]) as usize;
                if let Some(report::Block::Link(target)) = self.result.get(n) {
                    self.link = Some(target.clone());
                }
            }
            "close-link" => self.link = None,
            "open-link" => {
                if let Some(href) = self.link.take()
                    && action["address"] == href
                    && let Some(url) = report::web_link(&href)
                {
                    cx.open_url(url.as_str());
                }
            }
            "activity" => {
                self.show_events = !self.show_events;
                self.event_page = None;
            }
            "latest" => self.event_page = None,
            "reconnect" => {
                if self.pending.is_empty() && self.offline {
                    if let Some(panel) = &self.system {
                        if !self.conflict {
                            self.error = "desktopLoading".into();
                        }
                        panel.emit(crate::indicator::Action::Reconnect(
                            w.window_handle().window_id(),
                        ));
                    } else {
                        self.connected(w, cx);
                    }
                }
            }
            "reload" => {
                if self.pending.is_empty() && !self.offline {
                    self.dirty = false;
                    self.conflict = false;
                    self.view.detached = false;
                    self.view.other_draft = None;
                    self.view.typed_here = false;
                    self.error.clear();
                    self.address.clear();
                    self.draft_loaded = false;
                    self.request(json!({"op":"sync","force":true}), w, cx);
                }
            }
            "scale-menu" => {
                self.scale_menu = !self.scale_menu;
                self.system_menu = false;
            }
            "dismiss" => self.error.clear(),
            "studio" | "projects-browser" => self.request(json!({"op":op}), w, cx),
            "task-browser" => self.request(action.clone(), w, cx),
            "settings" => {
                self.scale_menu = false;
                let mut data = action.clone();
                data["revision"] = self.settings["revision"].clone();
                self.request(data, w, cx)
            }
            "select" | "compose" | "window-go" | "notification" => {
                if self.offline || self.sending() || self.editor.read(cx).composing() {
                    return;
                }
                if self.dirty {
                    if self.draft_allowed && !self.conflict {
                        self.defer(action.clone(), cx);
                        self.save(w, cx);
                    } else {
                        self.panel = false;
                        self.abandon = Some(action.clone());
                        self.update_editor(cx);
                    }
                } else {
                    self.notice.clear();
                    self.request(action.clone(), w, cx);
                }
            }
            "events" => {
                let mut cmd = self.payload("events");
                cmd["before"] = action["before"].clone();
                self.request(cmd, w, cx);
            }
            "tasks" | "attention" | "project-items" => self.request(action.clone(), w, cx),
            _ => {}
        }
        cx.notify();
    }

    fn narrow(&self, w: &Window) -> bool {
        w.viewport_size().width < px(860. * self.scale())
    }
}
