use super::*;

pub(super) struct WindowView {
    pub header: Value,
    pub target: Value,
    pub initial: Option<Value>,
    pub query: Entity<Editor>,
    pub project: Vec<Value>,
    pub more: bool,
    pub alternative: Option<Value>,
    pub other_draft: Option<Value>,
    pub detached: bool,
    pub typed_here: bool,
    pub shown: Option<String>,
}

impl WindowView {
    pub fn new(cx: &mut Context<Desktop>) -> Self {
        Self {
            header: Value::Null,
            target: Value::Null,
            initial: None,
            query: cx.new(|cx| Editor::new(cx)),
            project: Vec::new(),
            more: false,
            alternative: None,
            other_draft: None,
            detached: false,
            typed_here: false,
            shown: None,
        }
    }

    pub fn destination(&self, kind: &str, values: Value) -> Value {
        let mut target = json!({
            "v":1, "profile":self.header["profile"],
            "instance":self.header["instance"], "kind":kind
        });
        if let Some(fields) = values.as_object() {
            for (name, value) in fields {
                target[name] = value.clone();
            }
        }
        target
    }

    pub fn live(&self) -> bool {
        self.header["v"] == 1 && number(&self.header["number"]) > 0
    }
}

impl Desktop {
    pub(super) fn readable_draft(&self, value: String) -> String {
        if self.task["question"].is_null() || value.is_empty() {
            return value;
        }
        let Ok(rows) = serde_json::from_str::<Vec<Value>>(&value) else {
            return value;
        };
        let questions = list(&self.task["question"]["items"]);
        if rows.len() != questions.len() {
            return value;
        }
        let mut lines = Vec::new();
        for (i, answer) in rows.iter().enumerate() {
            let item = &questions[i];
            let mut parts = Vec::new();
            for choice in list(&answer["choices"]) {
                let Some(index) = choice.as_u64() else {
                    return value;
                };
                let Some(option) = list(&item["options"]).get(index as usize) else {
                    return value;
                };
                parts.push(text(&option["label"]));
            }
            if let Some(t) = answer["text"].as_str().filter(|v| !v.is_empty()) {
                parts.push(t);
            }
            lines.push(format!(
                "{}. {}\n{}",
                i + 1,
                text(&item["question"]),
                parts.join(" · ")
            ));
        }
        lines.join("\n\n")
    }

    pub fn window_failed(&mut self, cx: &mut Context<Self>) {
        self.error = "windowFailed".into();
        cx.notify();
    }

    pub fn poll_window(&mut self, cycle: u64, w: &mut Window, cx: &mut Context<Self>) {
        if self.offline
            || !self.pending.is_empty()
            || self.records.is_some()
            || !self.options.smoke && !w.is_visible()
            || self.system.as_ref().is_some_and(|s| s.suspended)
        {
            return;
        }
        let active = matches!(text(&self.task["state"]), "running" | "queued");
        if self.words.is_null() || active || cycle.is_multiple_of(4) {
            self.request(json!({"op":"sync","cycle":cycle}), w, cx);
        }
    }

    pub(super) fn take_view(&mut self, v: &mut Value, w: &mut Window, cx: &mut Context<Self>) {
        if v["window"]["v"] != 1 || self.system.is_none() {
            return;
        }
        if self.view.header != v["window"] {
            self.view.header = v["window"].take();
            w.set_window_title(&format!(
                "{} · Stolz AI",
                number(&self.view.header["number"])
            ));
            if let Some(panel) = &self.system {
                panel.emit(crate::indicator::Action::WindowsReady);
            }
        }
        let changed = self.view.target != v["target"];
        self.view.target = v["target"].take();
        self.view.initial = None;
        self.view.project = list(&v["projectItems"]).to_vec();
        self.view.more = v["projectMore"] == true;
        let picker = self.view.target["kind"] == "picker";
        let hint = self.word("windowFind");
        let s = self.scale();
        self.view.query.update(cx, |ed, cx| {
            if ed.hint != hint || ed.scale != s || ed.enabled != picker {
                ed.enabled = picker;
                ed.hint = hint;
                ed.scale = s;
                cx.notify();
            }
            if picker && changed {
                w.focus(&ed.focus, cx);
            }
        });
        if v["unavailable"] == true {
            self.error = "windowTargetGone".into();
        }
    }

    pub(super) fn visible_event(&mut self, w: &mut Window, cx: &mut Context<Self>) {
        let Some(event) = self.task["event"].as_str() else {
            return;
        };
        if !self.pending.is_empty()
            || !self.draft_loaded
            || self.offline
            || self.view.shown.as_deref() == Some(event)
            || !self.can_read(w)
        {
            return;
        }
        let event = event.to_owned();
        let address = self.address.clone();
        let weak = cx.weak_entity();
        w.on_next_frame(move |w, app| {
            let _ = weak.update(app, |this, cx| {
                if this.can_read(w)
                    && !this.offline
                    && this.pending.is_empty()
                    && this.task["event"] == event
                    && this.address == address
                    && this.view.shown.as_ref() != Some(&event)
                {
                    this.view.shown = Some(event.clone());
                    this.request(
                        json!({"op":"shown","id":this.task["id"],"event":event,"address":address}),
                        w,
                        cx,
                    );
                }
            });
        });
    }

    fn can_read(&self, w: &Window) -> bool {
        w.is_visible()
            && w.is_window_active()
            && !self.close_guard
            && !self.conflict
            && self.records.is_none()
            && !self.system_menu
            && !self.scale_menu
            && !self.show_events
            && self.inbox.is_none()
            && !(self.narrow(w) && self.panel)
            && !self.system.as_ref().is_some_and(|s| s.suspended)
    }

    pub(super) fn window_action(
        &mut self,
        action: &Value,
        w: &mut Window,
        cx: &mut Context<Self>,
    ) -> bool {
        let op = text(&action["op"]);
        match op {
            "new-window" if self.view.live() && !self.offline => {
                if let Some(panel) = &self.system {
                    panel.emit(crate::indicator::Action::New(Some(
                        action["target"].clone(),
                    )));
                }
            }
            "open-notice" => {
                if let Some(next) = self.view.alternative.take()
                    && let Some(panel) = &self.system
                {
                    panel.emit(crate::indicator::Action::New(Some(next)));
                }
            }
            "drop-notice" => self.view.alternative = None,
            "compare" if self.conflict && !self.view.detached && !self.offline => {
                self.request(self.payload("compare"), w, cx);
            }
            "keep-local" => {
                if self.pending.is_empty()
                    && self.conflict
                    && !self.offline
                    && !self.view.detached
                    && let Some(saved) = self.view.other_draft.take()
                    && saved["unknown"] != true
                    && saved["address"] == self.address
                {
                    self.draft_revision = number(&saved["revision"]);
                    self.save(w, cx);
                }
            }
            "close-comparison" => self.view.other_draft = None,
            _ => return false,
        }
        cx.notify();
        true
    }
}
