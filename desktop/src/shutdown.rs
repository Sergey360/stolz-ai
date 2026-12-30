//! One short-lived owner pipe per confirmation. The indicator never gets its ticket.
use super::{Action, Shell, WindowId, Worker};
use gpui::AsyncApp;
use serde_json::{Value, json};

#[derive(Clone, Debug)]
pub enum Command {
    Open,
    Cancel,
    Confirm,
    Check,
}

#[derive(Clone, Default)]
pub enum Screen {
    #[default]
    Hidden,
    Loading,
    Review {
        busy: bool,
        counts: Value,
    },
    Draft,
    Stale,
    Offline,
    Stopping,
    Delayed,
    Unknown,
}

impl Screen {
    pub fn hidden(&self) -> bool {
        matches!(self, Self::Hidden)
    }

    pub fn committed(&self) -> bool {
        matches!(self, Self::Stopping | Self::Delayed | Self::Unknown)
    }
}

#[derive(Default)]
pub(super) struct Control {
    generation: u64,
    screen: Screen,
    owner: Option<WindowId>,
    worker: Option<Worker>,
    checks: u8,
}

impl Shell {
    pub(super) fn stopping(&self) -> bool {
        self.stop.screen.committed()
    }

    fn display_stop(&mut self, screen: Screen, cx: &mut AsyncApp) {
        let all = screen.committed();
        self.stop.screen = screen;
        for handle in &self.windows {
            let value = if all || self.stop.owner == Some(handle.window_id()) {
                self.stop.screen.clone()
            } else {
                Screen::Hidden
            };
            let _ = handle.update(cx, |d, w, cx| {
                d.stop_screen(value, self.stop.generation, w, cx);
            });
        }
    }

    fn clear_stop(&mut self, cx: &mut AsyncApp) {
        self.stop.worker = None;
        self.stop.owner = None;
        self.stop.generation += 1;
        self.display_stop(Screen::Hidden, cx);
    }

    pub(super) fn closing_view(&mut self, id: WindowId, cx: &mut AsyncApp) {
        if self.stop.owner == Some(id) && !self.stopping() {
            self.clear_stop(cx);
        }
    }

    fn send_stop(&mut self, payload: Value, cx: &mut AsyncApp) {
        let generation = self.stop.generation;
        let next = self
            .stop
            .worker
            .as_ref()
            .and_then(|worker| worker.request(payload).then(|| worker.replies.clone()));
        let tx = self.panel.tx.clone();
        cx.spawn(async move |_| {
            let reply = match next {
                Some(rx) => rx.recv().await.ok(),
                None => None,
            };
            let _ = tx.send(Action::StopReply(generation, reply)).await;
        })
        .detach();
    }

    fn protected_input(&self, cx: &mut AsyncApp) -> bool {
        self.windows.iter().any(|handle| {
            handle
                .update(cx, |d, _, cx| d.protected_input(cx))
                .unwrap_or(true)
        })
    }

    pub(super) fn stop_action(
        &mut self,
        id: WindowId,
        action: Command,
        generation: u64,
        cx: &mut AsyncApp,
    ) {
        if !self.windows.iter().any(|h| h.window_id() == id) {
            return;
        }
        if matches!(action, Command::Open) && !self.stopping() {
            self.clear_stop(cx);
            self.stop.owner = Some(id);
            if self.profile.is_empty() || !self.online {
                self.display_stop(Screen::Offline, cx);
                return;
            }
            if self.protected_input(cx) {
                self.display_stop(Screen::Draft, cx);
                return;
            }
            let mut opts = self.opts.clone();
            opts.existing = true;
            self.stop.worker = Some(Worker::new(opts));
            self.display_stop(Screen::Loading, cx);
            self.send_stop(json!({"op":"preview-stop","profile":self.profile}), cx);
            return;
        }
        if self.stop.generation != generation {
            return;
        }
        if matches!(action, Command::Check) && matches!(self.stop.screen, Screen::Delayed) {
            self.stop.checks = 0;
            self.display_stop(Screen::Stopping, cx);
            self.send_stop(json!({"op":"check-stop"}), cx);
            return;
        }
        if self.stop.owner != Some(id) || self.stopping() {
            return;
        }
        match action {
            Command::Cancel => self.clear_stop(cx),
            Command::Confirm => {
                let Screen::Review { busy, .. } = self.stop.screen else {
                    return;
                };
                // Recheck *every* window on the UI thread, then freeze all editors
                // without yielding. The service revalidates the work separately.
                if self.protected_input(cx) {
                    self.stop.worker = None;
                    self.display_stop(Screen::Draft, cx);
                    return;
                }
                self.stop.checks = 0;
                self.display_stop(Screen::Stopping, cx);
                self.send_stop(json!({"op":"confirm-stop","interrupt":busy}), cx);
            }
            _ => {}
        }
    }

    pub(super) fn stop_reply(
        &mut self,
        generation: u64,
        reply: Option<Value>,
        cx: &mut AsyncApp,
    ) -> bool {
        if self.stop.generation != generation {
            return true;
        }
        match self.stop.screen {
            Screen::Loading => {
                let next = match reply {
                    Some(v)
                        if v["ok"] == true
                            && v["value"]["busy"].is_boolean()
                            && v["value"]["counts"].is_object() =>
                    {
                        Screen::Review {
                            busy: v["value"]["busy"] == true,
                            counts: v["value"]["counts"].clone(),
                        }
                    }
                    _ => Screen::Offline,
                };
                self.display_stop(next, cx);
            }
            Screen::Stopping => match reply {
                Some(v) if v["ok"] == true && v["value"]["stopped"] == true => return false,
                Some(v) if v["ok"] == true && v["value"]["stopped"] == false => {
                    self.stop.checks += 1;
                    if self.stop.checks >= 8 {
                        self.display_stop(Screen::Delayed, cx);
                    } else {
                        self.send_stop(json!({"op":"check-stop"}), cx);
                    }
                }
                Some(v) if v["error"] == "stale" => self.display_stop(Screen::Stale, cx),
                _ => self.display_stop(Screen::Unknown, cx),
            },
            _ => {}
        }
        true
    }
}
