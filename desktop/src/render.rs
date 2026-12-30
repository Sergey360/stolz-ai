use super::{Desktop, list, number, short, text};
use crate::report::{self, Block};
use gpui::{prelude::*, *};
use serde_json::{Value, json};

#[path = "window_render.rs"]
mod window_render;

const CANVAS: u32 = 0x16201f;
const SIDE: u32 = 0x101918;
const LINE: u32 = 0x2d3d3a;
const SUB: u32 = 0xadc2bb;
const FG: u32 = 0xeff8f5;
const MINT: u32 = 0x62e0bd;
const TILE: u32 = 0x1e2d2a;
const ACTIVE: u32 = 0x144e43;
const AMBER: u32 = 0xf4cb8b;

fn logo(n: f32) -> impl IntoElement {
    canvas(
        |_, _, _| (),
        move |b, _, w, _| {
            let p = |x: f32, y: f32| {
                b.origin + point(b.size.width * (x / 64.), b.size.height * (y / 64.))
            };
            let mut a = PathBuilder::fill();
            a.move_to(p(56., 5.));
            a.line_to(p(25., 5.));
            a.cubic_bezier_to(p(5., 23.), p(13.4, 5.), p(5., 12.6));
            a.cubic_bezier_to(p(13.3, 37.5), p(5., 29.), p(8.1, 34.2));
            a.line_to(p(26.8, 24.));
            a.line_to(p(23., 24.));
            a.cubic_bezier_to(p(19.9, 21.3), p(21., 24.), p(19.9, 22.9));
            a.cubic_bezier_to(p(24., 18.), p(19.9, 19.5), p(21.3, 18.));
            a.line_to(p(43., 18.));
            a.close();
            if let Ok(path) = a.build() {
                w.paint_path(path, rgb(FG));
            }
            let mut middle = PathBuilder::fill();
            middle.move_to(p(15.2, 41.));
            middle.line_to(p(35., 21.2));
            middle.line_to(p(49., 21.2));
            middle.line_to(p(29.2, 41.));
            middle.close();
            if let Ok(path) = middle.build() {
                w.paint_path(path, rgb(FG));
            }
            let mut c = PathBuilder::fill();
            c.move_to(p(8., 59.));
            c.line_to(p(39., 59.));
            c.cubic_bezier_to(p(59., 41.), p(50.6, 59.), p(59., 51.4));
            c.cubic_bezier_to(p(50.7, 26.5), p(59., 35.), p(55.9, 29.8));
            c.line_to(p(37.2, 40.));
            c.line_to(p(41., 40.));
            c.cubic_bezier_to(p(44.1, 42.7), p(43., 40.), p(44.1, 41.1));
            c.cubic_bezier_to(p(40., 46.), p(44.1, 44.5), p(42.7, 46.));
            c.line_to(p(21., 46.));
            c.close();
            if let Ok(path) = c.build() {
                w.paint_path(path, rgb(MINT));
            }
        },
    )
    .size(px(n))
}

fn trash(n: f32) -> impl IntoElement {
    canvas(
        |_, _, _| (),
        move |b, _, w, _| {
            let p = |x: f32, y: f32| {
                b.origin + point(b.size.width * (x / 24.), b.size.height * (y / 24.))
            };
            let mut path = PathBuilder::stroke(px(n / 11.));
            path.move_to(p(3., 6.));
            path.line_to(p(21., 6.));
            path.move_to(p(9., 6.));
            path.line_to(p(9., 3.));
            path.line_to(p(15., 3.));
            path.line_to(p(15., 6.));
            path.move_to(p(5., 6.));
            path.line_to(p(6.6, 21.));
            path.line_to(p(17.4, 21.));
            path.line_to(p(19., 6.));
            for x in [10., 14.] {
                path.move_to(p(x, 10.));
                path.line_to(p(x, 17.))
            }
            if let Ok(path) = path.build() {
                w.paint_path(path, rgb(0x9eb3aa));
            }
        },
    )
    .size(px(n))
    .flex_none()
}

fn column() -> Div {
    div().flex().flex_col().min_w_0().min_h_0()
}
fn row() -> Div {
    div().flex().items_center().min_w_0()
}
fn button(
    id: impl Into<SharedString>,
    label: String,
    payload: Value,
    scale: f32,
    cx: &Context<Desktop>,
) -> Stateful<Div> {
    let a = payload.clone();
    let b = payload.clone();
    let weak = cx.weak_entity();
    div()
        .id(id.into())
        .focusable()
        .tab_stop(true)
        .role(Role::Button)
        .aria_label(label.clone())
        .cursor_pointer()
        .flex()
        .items_center()
        .justify_center()
        .text_size(px(13. * scale))
        .line_height(px(18. * scale))
        .text_color(rgb(SUB))
        .px(px(11. * scale))
        .py(px(6. * scale))
        .rounded(px(7. * scale))
        .border_1()
        .border_color(transparent_black())
        .hover(|a| a.bg(rgb(LINE)).text_color(rgb(FG)))
        .focus_visible(|a| a.border_color(rgb(MINT)))
        .on_click(cx.listener(move |this, _, w, cx| this.do_action(&payload, w, cx)))
        .on_key_down(cx.listener(move |this, e: &KeyDownEvent, w, cx| {
            if !e.is_held && matches!(e.keystroke.key.as_str(), "enter" | "space") {
                this.do_action(&a, w, cx);
                cx.stop_propagation();
                w.prevent_default();
            }
        }))
        .on_a11y_action(AccessibleAction::Click, move |_, w, cx| {
            let _ = weak.update(cx, |this, cx| this.do_action(&b, w, cx));
        })
        .child(label)
}
fn transparent_black() -> Hsla {
    hsla(0., 0., 0., 0.)
}

impl Desktop {
    fn record_panel(&self, v: &Value, s: f32, cx: &Context<Self>) -> Stateful<Div> {
        let node = !text(&v["node"]).is_empty();
        let forbidden = !text(&v["reason"]).is_empty();
        let mode = text(&v["mode"]);
        let heading = self.word(match mode {
            "plan" => "removePlan",
            "previous" => "removePrevious",
            _ if forbidden => "removeAborted",
            _ if node => "removeStageTitle",
            _ => "removeTaskTitle",
        });
        let mut card = column()
            .flex_none()
            .w_full()
            .max_w(px(670. * s))
            .mx_auto()
            .p(px(20. * s))
            .bg(rgb(TILE))
            .border_1()
            .border_color(rgb(LINE))
            .rounded(px(14. * s))
            .gap(px(14. * s))
            .child(
                div()
                    .text_size(px(20. * s))
                    .line_height(px(28. * s))
                    .font_weight(FontWeight::SEMIBOLD)
                    .child(heading.clone()),
            );
        let mut actions = row().flex_wrap().gap(px(8. * s)).justify_end();
        let back = button(
            "record-back",
            self.word("removeBack"),
            json!({"op":"records-back"}),
            s,
            cx,
        )
        .bg(rgb(LINE))
        .track_focus(&self.record_focus);
        if mode == "plan" {
            card = card.child(
                div()
                    .text_color(rgb(SUB))
                    .child(short(text(&self.task["rootGoal"]), 180)),
            );
            let active = list(&self.task["stages"]);
            if active.is_empty() {
                card = card.child(self.word("removeEmpty"))
            }
            for (index, stage) in active.iter().enumerate() {
                let name = format!("{}. {}", index + 1, text(&stage["title"]));
                card=card.child(column().flex_none().rounded(px(9.*s)).bg(rgb(SIDE)).p(px(12.*s)).gap(px(6.*s))
                    .child(name.clone())
                    .child(row().justify_end().flex_wrap().when(self.view.live(), |r| {
                        let dest = self.view.destination("stage", json!({
                            "project":self.task["projectKey"],"id":self.task["id"],"node":stage["id"]
                        }));
                        r.child(button(format!("open-stage-{index}"), self.word("openWindow"),
                            json!({"op":"new-window","target":dest}), s, cx)
                            .aria_label(format!("{} · {name}",self.word("openWindow")))
                            .text_color(rgb(MINT)))
                    }).child(
                        button(format!("remove-stage-{index}"),self.word("removeStage"),
                            json!({"op":"remove-preview","id":self.task["id"],"node":stage["id"]}),s,cx)
                            .aria_label(format!("{} · {name}",self.word("removeStage"))).text_color(rgb(0xfcae9c)))));
            }
            if !list(&self.task["previous"]).is_empty() {
                card = card.child(
                    div()
                        .text_color(rgb(SUB))
                        .child(self.word("removePrevious")),
                );
                for (i, stage) in list(&self.task["previous"]).iter().enumerate() {
                    card = card.child(
                        button(
                            format!("earlier-{i}"),
                            text(&stage["title"]).to_string(),
                            json!({"op":"earlier-stage","id":self.task["id"],"node":stage["id"]}),
                            s,
                            cx,
                        )
                        .justify_start()
                        .text_color(rgb(MINT)),
                    );
                }
            }
        } else if mode == "previous" {
            card = card.child(
                div()
                    .text_color(rgb(SUB))
                    .child(text(&v["goal"]).to_owned()),
            );
            if !text(&v["result"]).is_empty() {
                card = card.child(div().child(short(text(&v["result"]), 12000)))
            }
        } else {
            card = card.child(
                column()
                    .flex_none()
                    .rounded(px(8. * s))
                    .bg(rgb(SIDE))
                    .p(px(13. * s))
                    .gap(px(6. * s))
                    .child(
                        div()
                            .font_weight(FontWeight::SEMIBOLD)
                            .child(text(&v["title"]).to_owned()),
                    )
                    .child(
                        div()
                            .text_color(rgb(SUB))
                            .text_size(px(13. * s))
                            .child(text(&v["root"]).to_owned()),
                    ),
            );
            if forbidden {
                card = card.child(
                    div()
                        .text_color(rgb(AMBER))
                        .child(self.word(text(&v["reason"]))),
                );
                for consumer in list(&v["consumers"]) {
                    card = card.child(div().child(format!("•  {}", text(consumer))));
                }
            } else {
                card = card.child(self.word(if node {
                    "removeStageHelp"
                } else {
                    "removeTaskHelp"
                }));
                if node && number(&v["obligations"]) > 0 {
                    card = card.child(format!(
                        "{} · {}",
                        self.word("removeObligations"),
                        number(&v["obligations"])
                    ));
                }
                if !node && number(&v["stages"]) > 0 {
                    card = card.child(format!(
                        "{} · {}",
                        self.word("removePlan"),
                        number(&v["stages"])
                    ))
                }
                if node && number(&v["stages"]) == 1 {
                    card = card.child(self.word("removeLast"))
                }
                if v["question"] == true {
                    card = card.child(div().text_color(rgb(AMBER)).child(self.word("removeAlert")))
                }
                let mut retained = self.word("removeFiles");
                if v["linked"] == true {
                    retained.push(' ');
                    retained.push_str(&self.word("removeSpec"))
                }
                card = card.child(div().text_color(rgb(SUB)).child(retained));
                if v["historyChoice"] == true {
                    let symbol = if self.erase { "✓" } else { "○" };
                    card = card.child(
                        button(
                            "erase-stage",
                            format!("{symbol}  {}", self.word("removeErase")),
                            json!({"op":"records-choice"}),
                            s,
                            cx,
                        )
                        .justify_start()
                        .bg(rgb(SIDE))
                        .text_color(rgb(if self.erase {
                            AMBER
                        } else {
                            FG
                        })),
                    );
                    card = card.child(div().text_color(rgb(SUB)).child(self.word(if self.erase {
                        "removeEraseHelp"
                    } else {
                        "removeStageHistory"
                    })));
                }
            }
        }
        actions = actions.child(back);
        if !forbidden && mode == "remove" && v["token"].is_string() {
            if self.pending.is_empty() {
                let label = self.word(if !node {
                    "removeTask"
                } else if self.erase {
                    "removeStage"
                } else {
                    "removeAction"
                });
                actions = actions.child(
                    button(
                        "confirm-removal",
                        label,
                        json!({"op":"records-confirm","token":v["token"]}),
                        s,
                        cx,
                    )
                    .bg(rgb(0x592f2c))
                    .text_color(rgb(0xffc7ba))
                    .border_color(rgb(0xa95349)),
                );
            } else {
                actions = actions.child(self.word("waiting"))
            }
        }
        column()
            .w_full()
            .h_full()
            .id("record-sheet")
            .role(Role::Dialog)
            .aria_label(heading)
            .overflow_y_scroll()
            .p(px(18. * s))
            .child(card.child(actions))
    }

    fn stop_panel(&self, s: f32, cx: &Context<Self>) -> Stateful<Div> {
        use crate::indicator::StopScreen;
        let mut card = column()
            .max_w(px(560. * s))
            .w_full()
            .gap(px(14. * s))
            .bg(rgb(SIDE))
            .border_1()
            .border_color(rgb(LINE))
            .rounded(px(14. * s))
            .p(px(22. * s))
            .child(
                row().gap(px(10. * s)).child(logo(26. * s)).child(
                    div()
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_size(px(18. * s))
                        .child(self.word("desktopStop")),
                ),
            );
        let action = |name, op| {
            button(
                name,
                self.word(name),
                json!({"op":op,"generation":self.stop_generation}),
                s,
                cx,
            )
        };
        let mut actions = row().gap(px(8. * s)).flex_wrap().justify_end();
        if !self.shutdown.committed() {
            actions = actions.child(
                action("stopKeep", "stop-cancel")
                    .bg(rgb(ACTIVE))
                    .text_color(rgb(MINT)),
            );
        }
        let message = match &self.shutdown {
            StopScreen::Review { busy, counts } => {
                card = card.child(div().text_color(rgb(SUB)).child(self.word("stopScope")));
                if *busy {
                    card = card.child(div().text_color(rgb(AMBER)).child(self.word("stopBusy")));
                    let mut table = column()
                        .gap(px(6. * s))
                        .bg(rgb(TILE))
                        .p(px(12. * s))
                        .rounded(px(8. * s));
                    for (key, label) in [
                        ("running", "stopRunning"),
                        ("waiting", "stopWaiting"),
                        ("scenarios", "stopScenarios"),
                        ("initiatives", "stopInitiatives"),
                        ("transfers", "stopTransfers"),
                        ("messages", "stopMessages"),
                        ("operations", "stopOperations"),
                    ] {
                        let amount = number(&counts[key]);
                        if amount > 0 {
                            table = table.child(
                                row()
                                    .gap(px(14. * s))
                                    .justify_between()
                                    .child(self.word(label))
                                    .child(
                                        div()
                                            .flex_none()
                                            .font_weight(FontWeight::SEMIBOLD)
                                            .child(amount.to_string()),
                                    ),
                            );
                        }
                    }
                    card = card.child(table).child(self.word("stopWarn"));
                }
                actions = actions.child(
                    action(
                        if *busy { "stopAnyway" } else { "desktopStop" },
                        "stop-confirm",
                    )
                    .border_color(rgb(LINE))
                    .text_color(rgb(AMBER)),
                );
                if *busy { "stopFormat" } else { "stopIdle" }
            }
            StopScreen::Draft => "stopDraft",
            StopScreen::Stale => {
                actions = actions.child(action("stopRefresh", "stop-open").bg(rgb(TILE)));
                "stopStale"
            }
            StopScreen::Offline => "stopOffline",
            StopScreen::Stopping => "stopPending",
            StopScreen::Delayed | StopScreen::Unknown => {
                if matches!(self.shutdown, StopScreen::Delayed) {
                    actions = actions.child(
                        action("stopCheck", "stop-check")
                            .bg(rgb(ACTIVE))
                            .text_color(rgb(MINT)),
                    );
                }
                actions = actions.child(action("trayClose", "close-window").bg(rgb(TILE)));
                if matches!(self.shutdown, StopScreen::Delayed) {
                    "stopDelayed"
                } else {
                    "stopLost"
                }
            }
            _ => "stopPreview",
        };
        card = card
            .child(
                div()
                    .text_size(px(13. * s))
                    .text_color(rgb(SUB))
                    .child(self.word(message)),
            )
            .child(actions);
        column()
            .id("stop-service-panel")
            .role(Role::Dialog)
            .aria_label(self.word("desktopStop"))
            .size_full()
            .overflow_y_scroll()
            .items_center()
            .p(px(20. * s))
            .child(card.flex_none())
    }

    fn header(&self, w: &Window, cx: &Context<Self>) -> Div {
        let s = self.scale();
        let sidebar = self.narrow(w) || self.hide_panel;
        let mut bar = row()
            .flex_none()
            .w_full()
            .justify_between()
            .px(px(16. * s))
            .py(px(10. * s))
            .border_b_1()
            .border_color(rgb(LINE));
        let mut title = row().flex_1().gap(px(8. * s)).overflow_hidden();
        title = title.child(
            button(
                "side",
                if sidebar { "☰".into() } else { "‹".into() },
                json!({"op":"sidebar"}),
                s,
                cx,
            )
            .aria_label(self.word("projects")),
        );
        let compact = w.viewport_size().width < px(520. * s);
        if self.view.live() {
            title = title.child(self.badge(s));
        } else if sidebar {
            title = title.child(logo(24. * s))
        }
        if self.view.live() && compact {
            title = title.flex_1();
        } else if let Some(current) = self.cards.iter().find(|r| r["id"] == self.task["id"]) {
            title = title.child(
                div()
                    .text_color(rgb(SUB))
                    .text_size(px(13. * s))
                    .truncate()
                    .child(if let Some(branch) = current["branch"].as_str() {
                        format!("{} · {branch}", text(&current["projectName"]))
                    } else {
                        text(&current["projectName"]).to_owned()
                    }),
            );
        } else {
            title = title.child(div().truncate().child("Stolz AI"))
        }
        let status = text(&self.task["state"]);
        let mut controls = row().gap(px(4. * s));
        if !status.is_empty() && w.viewport_size().width > px(590. * s) {
            controls = controls.child(
                div()
                    .text_size(px(12. * s))
                    .px(px(10. * s))
                    .text_color(rgb(
                        if matches!(status, "blocked" | "planning" | "review") {
                            AMBER
                        } else {
                            MINT
                        },
                    ))
                    .child(self.word(status)),
            );
        }
        if self.view.live() && !self.offline {
            if self.task["id"].as_str().is_some_and(|id| !id.is_empty())
                && !self.view.detached
                && self.view.target["id"] == self.task["id"]
            {
                let address =
                    if let Some(node) = self.task["focus"].as_str().filter(|v| !v.is_empty()) {
                        self.view.destination(
                            "stage",
                            json!({
                                "project":self.task["projectKey"],"id":self.task["id"],"node":node
                            }),
                        )
                    } else {
                        self.view.target.clone()
                    };
                controls = controls.child(self.open_in("open-current", address, "", cx));
            }
            controls = controls.child(self.open_in(
                "new-window",
                self.view.destination("picker", json!({})),
                "",
                cx,
            ));
        }
        let lang = text(&self.settings["language"]);
        if !lang.is_empty() && (!self.view.live() || !compact) {
            controls = controls
                .child(
                    button(
                        "language",
                        if lang == "en" {
                            "RU".into()
                        } else {
                            "EN".into()
                        },
                        json!({"op":"settings","language":if lang=="en"{"ru"}else{"en"}}),
                        s,
                        cx,
                    )
                    .aria_label(self.word("language")),
                )
                .child(
                    button(
                        "scale",
                        format!("{}%  ⌄", number(&self.settings["scale"])),
                        json!({"op":"scale-menu"}),
                        s,
                        cx,
                    )
                    .aria_label(self.word("scale")),
                );
        }
        if self.system.is_some() {
            controls = controls.child(
                button(
                    "desktop-options",
                    "⚙".into(),
                    json!({"op":"shell-opts"}),
                    s,
                    cx,
                )
                .aria_label(self.word("trayOptions")),
            );
        }
        let close = self.word("trayClose");
        controls = controls.child(
            button(
                "close-window",
                "×".into(),
                json!({"op":"close-window"}),
                s,
                cx,
            )
            .text_size(px(20. * s))
            .flex_none()
            .aria_label(close.clone())
            .tooltip(move |_, cx| cx.new(|_| window_render::Hint(close.clone())).into()),
        );
        bar = bar.child(title).child(controls.flex_none());
        bar
    }

    fn sidebar(&self, narrow: bool, cx: &Context<Self>) -> Div {
        let s = self.scale();
        let mut panel = column()
            .h_full()
            .bg(rgb(SIDE))
            .border_r_1()
            .border_color(rgb(LINE))
            .px(px(12. * s))
            .py(px(15. * s))
            .gap(px(12. * s));
        panel = if narrow {
            panel.flex_1()
        } else {
            panel.flex_none().w(px(288. * s))
        };
        let brand = row().justify_between().px(px(5. * s)).child(
            row()
                .gap(px(8. * s))
                .child(logo(34. * s))
                .child(
                    div()
                        .font_weight(FontWeight::BOLD)
                        .text_size(px(19. * s))
                        .child("Stolz"),
                )
                .child(
                    div()
                        .text_color(rgb(MINT))
                        .font_weight(FontWeight::BOLD)
                        .text_size(px(19. * s))
                        .child("AI"),
                ),
        );
        panel = panel.child(if narrow {
            brand.child(button(
                "back",
                self.word("back"),
                json!({"op":"sidebar"}),
                s,
                cx,
            ))
        } else {
            brand
        });
        if !self.offline {
            let folders = self.word("dirBrowser");
            panel = panel.child(
                button(
                    "project-folders",
                    format!("{folders}  ↗"),
                    json!({"op":"projects-browser"}),
                    s,
                    cx,
                )
                .aria_label(folders)
                .justify_start(),
            );
            if self.task["id"].as_str().is_some_and(|id| !id.is_empty()) && !self.view.detached {
                let members = self.word("routeMembers");
                panel = panel.child(
                    button(
                        "task-browser",
                        format!("{members}  ↗"),
                        json!({"op":"task-browser","id":self.task["id"]}),
                        s,
                        cx,
                    )
                    .aria_label(members)
                    .justify_start(),
                );
            }
            let label = self.word("desktopPipelines");
            panel = panel.child(
                button(
                    "studio",
                    format!("{label}  ↗"),
                    json!({"op":"studio"}),
                    s,
                    cx,
                )
                .aria_label(label)
                .bg(rgb(TILE))
                .text_color(rgb(MINT))
                .justify_start(),
            );
        }
        let count = number(&self.counts["pending"]).max(number(&self.counts["unread"]));
        let inbox = self.inbox.is_some();
        let alerts = if inbox {
            self.word("back")
        } else {
            format!("{}    {}", self.word("inbox"), count)
        };
        panel = panel.child(
            button(
                "notifications",
                alerts,
                if inbox {
                    json!({"op":"hide-inbox"})
                } else {
                    json!({"op":"attention","offset":0})
                },
                s,
                cx,
            )
            .bg(rgb(TILE))
            .text_color(rgb(if count > 0 { AMBER } else { SUB }))
            .justify_start(),
        );
        let mut area = column()
            .id(if inbox { "alerts" } else { "tasks" })
            .flex_1()
            .overflow_y_scroll()
            .gap(px(3. * s));
        #[cfg(feature = "lab")]
        if self.options.scenario.starts_with("graphics") {
            area = area.track_scroll(&self.lab_rail);
        }
        let rows = self.inbox.as_ref().unwrap_or(&self.cards);
        let mut groups = Vec::<(String, String)>::new();
        for r in rows.iter().chain(if inbox {
            [].iter()
        } else {
            self.projects.iter()
        }) {
            let (key, name) = if r["projectKey"].is_string() {
                ("projectKey", "projectName")
            } else {
                ("key", "name")
            };
            if !groups.iter().any(|(k, _)| k == text(&r[key])) {
                groups.push((text(&r[key]).to_owned(), text(&r[name]).to_owned()))
            }
        }
        if inbox && rows.is_empty() {
            area = area.child(div().text_color(rgb(SUB)).child(self.word("caughtUp")));
        }
        for (index, (key, name)) in groups.iter().enumerate() {
            let mut group = row()
                .flex_none()
                .px(px(4. * s))
                .mt(px(7. * s))
                .min_h(px(30. * s))
                .justify_between()
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .truncate()
                        .font_weight(FontWeight::SEMIBOLD)
                        .child(name.clone()),
                );
            if !inbox && self.view.live() && !self.offline {
                group = group.child(self.open_in(
                    format!("project-window-{index}"),
                    self.view.destination("project", json!({"project":key})),
                    name,
                    cx,
                ));
            }
            if !inbox && self.projects.iter().any(|p| text(&p["key"]) == key) {
                group = group.child(
                    button(
                        format!("new-{index}"),
                        "+".into(),
                        json!({"op":"compose","key":key}),
                        s,
                        cx,
                    )
                    .aria_label(format!("{} · {name}", self.word("desktopExplain")))
                    .text_color(rgb(MINT))
                    .text_size(px(18. * s))
                    .py(px(2.)),
                );
            }
            area = area.child(group);
            for item in rows.iter().filter(|row| text(&row["projectKey"]) == key) {
                let active = item["id"] == self.task["id"];
                let title = short(text(&item["goal"]), if narrow { 60 } else { 38 });
                let mark = if item["questionId"].is_string() && item["delegated"] != true {
                    "?  "
                } else if item["state"] == "running" {
                    "●  "
                } else {
                    ""
                };
                let entry = button(
                    format!("t-{}", text(&item["id"])),
                    String::new(),
                    json!({"op":"select","id":item["id"]}),
                    s,
                    cx,
                )
                .flex_1()
                .min_w_0()
                .overflow_hidden()
                .justify_start()
                .text_color(rgb(if active { FG } else { SUB }))
                .child(
                    div()
                        .min_w_0()
                        .flex_1()
                        .truncate()
                        .child(format!("{mark}{title}")),
                )
                .py(px(8. * s))
                .aria_label(format!(
                    "{} · {}",
                    title,
                    self.word(text(&item["state"]))
                ));
                let remove = button(
                    format!("rm-{}", text(&item["id"])),
                    String::new(),
                    json!({"op":"remove-preview","id":item["id"],"node":""}),
                    s,
                    cx,
                )
                .aria_label(format!("{} · {title}", self.word("removeTask")))
                .px(px(7. * s))
                .py(px(7. * s))
                .child(trash(15. * s));
                area =
                    area.child(
                        row()
                            .flex_none()
                            .w_full()
                            .rounded(px(7. * s))
                            .bg(rgb(if active { ACTIVE } else { SIDE }))
                            .child(entry)
                            .when(self.view.live() && !self.offline, |r| {
                                r.child(self.open_in(
                                    format!("task-window-{}", text(&item["id"])),
                                    self.view.destination(
                                        "task",
                                        json!({"project":key,"id":item["id"]}),
                                    ),
                                    &title,
                                    cx,
                                ))
                            })
                            .child(remove),
                    );
            }
        }
        if if inbox { self.more_inbox } else { self.more } {
            area = area.child(button(
                "more",
                self.word("more"),
                if inbox {
                    json!({"op":"attention","offset":rows.len()})
                } else {
                    json!({"op":"tasks","offset":self.offset})
                },
                s,
                cx,
            ));
        }
        panel.child(area)
    }

    fn article(&self, s: f32, cx: &Context<Self>) -> Div {
        let mut body = column().gap(px(12. * s)).flex_none();
        let mut parity = 0;
        for (i, b) in self.result.iter().enumerate() {
            let block = match b {
                Block::Heading(t) => div()
                    .id(format!("head-{i}"))
                    .role(Role::Heading)
                    .aria_label(t.clone())
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(rgb(FG))
                    .text_size(px(if i == 0 { 22. * s } else { 18. * s }))
                    .line_height(px(28. * s))
                    .child(t.clone())
                    .into_any_element(),
                Block::Text(t) => div()
                    .text_color(rgb(0xd0e1dc))
                    .child(t.clone())
                    .into_any_element(),
                Block::Code(t) => div()
                    .id(format!("code-{i}"))
                    .overflow_x_scroll()
                    .bg(rgb(SIDE))
                    .rounded(px(9. * s))
                    .p(px(14. * s))
                    .font_family(if cfg!(target_os = "macos") {
                        "Menlo"
                    } else if cfg!(target_os = "linux") {
                        "DejaVu Sans Mono"
                    } else {
                        "Consolas"
                    })
                    .text_color(rgb(MINT))
                    .text_size(px(14. * s))
                    .child(t.clone())
                    .into_any_element(),
                Block::Link(url) => {
                    let mut entry = column().gap(px(5. * s)).items_start();
                    if self.link.as_ref() == Some(url) {
                        entry = entry
                            .child(
                                div()
                                    .text_size(px(13. * s))
                                    .text_color(rgb(SUB))
                                    .child(url.clone()),
                            )
                            .child(
                                row()
                                    .flex_wrap()
                                    .gap(px(8. * s))
                                    .child(button(
                                        format!("hide-{i}"),
                                        self.word("back"),
                                        json!({"op":"close-link"}),
                                        s,
                                        cx,
                                    ))
                                    .child(
                                        button(
                                            format!("open-{i}"),
                                            self.word("open"),
                                            json!({"op":"open-link","address":url}),
                                            s,
                                            cx,
                                        )
                                        .border_color(rgb(MINT))
                                        .text_color(rgb(MINT)),
                                    ),
                            );
                    } else {
                        let label = report::web_link(url)
                            .and_then(|u| u.host_str().map(|h| h.to_owned()))
                            .unwrap_or_default();
                        entry = entry.child(
                            button(
                                format!("link-{i}"),
                                format!("↗  {label}"),
                                json!({"op":"preview-link","index":i}),
                                s,
                                cx,
                            )
                            .aria_label(url.clone())
                            .text_color(rgb(MINT))
                            .px(px(1.)),
                        );
                    }
                    entry.into_any_element()
                }
                Block::Row(cols, header) => {
                    parity += 1;
                    let table = row()
                        .w_full()
                        .py(px(8. * s))
                        .px(px(11. * s))
                        .mt(px(if *header { 0. } else { -12. * s }))
                        .border_b_1()
                        .border_color(rgb(LINE))
                        .bg(rgb(if *header {
                            LINE
                        } else if parity % 2 == 0 {
                            TILE
                        } else {
                            CANVAS
                        }))
                        .text_color(rgb(if *header { MINT } else { FG }))
                        .text_size(px(14. * s));
                    table
                        .children(
                            cols.iter()
                                .map(|t| div().flex_1().min_w_0().child(t.clone())),
                        )
                        .into_any_element()
                }
            };
            body = body.child(block);
        }
        if !self.result.is_empty() {
            body = body.child(
                row().gap(px(8. * s)).child(
                    button(
                        "copy",
                        self.word("copy"),
                        json!({"op":"copy","source":"result"}),
                        s,
                        cx,
                    )
                    .border_color(rgb(LINE)),
                ),
            );
        }
        body
    }

    fn conversation(&self, s: f32, compact: bool, cx: &Context<Self>) -> Stateful<Div> {
        let t = &self.task;
        let mut container = column()
            .id(format!("thread-{}", text(&t["id"])))
            .flex_1()
            .overflow_y_scroll()
            .px(px(if compact { 14. * s } else { 32. * s }))
            .py(px(20. * s))
            .gap(px(18. * s));
        if t.is_null() {
            return container.child(div().text_color(rgb(SUB)).child(self.word("desktopEmpty")));
        }
        let mut item = column()
            .max_w(px(840. * s))
            .w_full()
            .mx_auto()
            .gap(px(17. * s))
            .flex_none();
        if t["preview"] == true {
            let root = self
                .view
                .destination("task", json!({"project":t["projectKey"],"id":t["id"]}));
            item = item
                .child(
                    button(
                        "stage-parent",
                        short(text(&t["rootGoal"]), 100),
                        json!({"op":"window-go","target":root}),
                        s,
                        cx,
                    )
                    .text_color(rgb(MINT))
                    .justify_start(),
                )
                .child(
                    div()
                        .text_size(px(13. * s))
                        .text_color(rgb(SUB))
                        .child(self.word("desktopReadOnly")),
                );
        }
        if !list(&t["stages"]).is_empty() || !list(&t["previous"]).is_empty() {
            item = item.child(
                row().justify_start().child(
                    button(
                        "stage-list",
                        format!(
                            "{} · {}  ›",
                            self.word("removePlan"),
                            list(&t["stages"]).len()
                        ),
                        json!({"op":"records-plan"}),
                        s,
                        cx,
                    )
                    .text_color(rgb(MINT))
                    .bg(rgb(TILE)),
                ),
            );
        }
        let goal = text(&t["goal"]);
        if t["state"] == "new" {
            item = item
                .child(
                    div()
                        .text_size(px(20. * s))
                        .font_weight(FontWeight::SEMIBOLD)
                        .child(format!("{} · {goal}", self.word("analysis"))),
                )
                .child(
                    div()
                        .text_color(rgb(SUB))
                        .child(self.word("desktopNewHint")),
                );
        } else {
            item = item.child(
                row().justify_end().child(
                    div()
                        .max_w(relative(0.88))
                        .bg(rgb(0x243b36))
                        .rounded(px(14. * s))
                        .px(px(17. * s))
                        .py(px(11. * s))
                        .child(goal.to_owned()),
                ),
            );
        }
        if self.event_total > 0 {
            item = item.child(
                row().child(
                    button(
                        "actions",
                        format!(
                            "{}  {}  ·  {}",
                            if self.show_events { "⌄" } else { "›" },
                            self.word("actions"),
                            self.event_total
                        ),
                        json!({"op":"activity"}),
                        s,
                        cx,
                    )
                    .px(px(2.)),
                ),
            );
        }
        if self.show_events {
            let events = self.event_page.as_ref().unwrap_or(&self.events);
            let mut list_box = column()
                .border_l_1()
                .border_color(rgb(LINE))
                .pl(px(12. * s))
                .gap(px(5. * s))
                .flex_none();
            if let Some(first) = events.first()
                && (if self.event_page.is_some() {
                    self.more_events
                } else {
                    self.event_total > events.len() as u64
                })
            {
                list_box = list_box.child(button(
                    "earlier",
                    self.word("desktopEarlier"),
                    json!({"op":"events","before":first["n"]}),
                    s,
                    cx,
                ));
            }
            if self.event_page.is_some() {
                list_box = list_box.child(button(
                    "latest",
                    self.word("desktopCurrent"),
                    json!({"op":"latest"}),
                    s,
                    cx,
                ));
            }
            for event in events {
                list_box = list_box.child(
                    div()
                        .text_color(rgb(SUB))
                        .text_size(px(13. * s))
                        .child(short(text(&event["text"]), 260)),
                );
            }
            item = item.child(list_box);
        }
        if self.result.is_empty()
            && !self.show_events
            && let Some(last) = self.events.last()
        {
            item = item.child(
                div()
                    .text_color(rgb(SUB))
                    .child(short(text(&last["text"]), 280)),
            );
        }
        item = item.child(self.article(s, cx));
        for decision in list(&t["decisions"]).iter().chain(list(&t["queued"])) {
            if let Some(body) = decision.as_str() {
                item = item.child(
                    div()
                        .rounded(px(8. * s))
                        .p(px(12. * s))
                        .bg(rgb(TILE))
                        .child(body.to_owned()),
                );
            }
        }
        if t["question"].is_null()
            && let Some(reason) = t["reason"].as_str().filter(|r| !r.is_empty())
        {
            item = item.child(div().text_color(rgb(AMBER)).child(reason.to_owned()));
        }
        container = container.child(item);
        container
    }

    fn question(&self, s: f32, cx: &Context<Self>) -> Stateful<Div> {
        let form = &self.task["question"];
        let questions = list(&form["items"]);
        let mut pane = column()
            .id("questions")
            .max_h(px(175. * s))
            .overflow_y_scroll()
            .w_full()
            .gap(px(6. * s))
            .mb(px(8. * s));
        let Some(q) = questions.get(self.part) else {
            return pane;
        };
        if questions.len() > 1 {
            let mut tabs = row().flex_wrap();
            for index in 0..questions.len() {
                tabs = tabs.child(
                    button(
                        format!("part-{index}"),
                        (index + 1).to_string(),
                        json!({"op":"part","index":index}),
                        s,
                        cx,
                    )
                    .bg(rgb(if index == self.part { ACTIVE } else { TILE })),
                );
            }
            pane = pane.child(tabs);
        }
        pane = pane.child(
            div()
                .font_weight(FontWeight::SEMIBOLD)
                .text_color(rgb(FG))
                .child(text(&q["question"]).to_owned()),
        );
        if form["auto"] == true {
            return pane.child(div().text_color(rgb(MINT)).child(self.word("desktopAuto")));
        }
        let mut options = row().flex_wrap().gap(px(6. * s));
        for (index, option) in list(&q["options"]).iter().enumerate() {
            let picked = self
                .answers
                .get(self.part)
                .is_some_and(|a| list(&a["choices"]).contains(&json!(index)));
            let caption = format!(
                "{}{}{}",
                if picked { "✓ " } else { "" },
                text(&option["label"]),
                option["description"]
                    .as_str()
                    .filter(|t| !t.is_empty())
                    .map(|v| format!(" · {v}"))
                    .unwrap_or_default()
            );
            options = options.child(
                button(
                    format!("choice-{index}"),
                    caption,
                    json!({"op":"choice","index":index}),
                    s,
                    cx,
                )
                .border_color(rgb(if picked { MINT } else { LINE }))
                .bg(rgb(if picked { ACTIVE } else { SIDE })),
            );
        }
        pane.child(options)
    }

    fn compose_ui(&self, s: f32, compact: bool, low: bool, cx: &Context<Self>) -> Div {
        let mut form = column()
            .flex_none()
            .w_full()
            .max_w(px(890. * s))
            .mx_auto()
            .rounded(px(15. * s))
            .p(px(12. * s))
            .gap(px(6. * s))
            .bg(rgb(TILE))
            .border_1()
            .border_color(rgb(0x405950));
        let question = !self.task["question"].is_null();
        if question {
            form = form.child(self.question(s, cx))
        }
        if self.task["route"] == "auto" {
            form = form.child(
                div()
                    .text_color(rgb(AMBER))
                    .text_size(px(12. * s))
                    .child(self.word("desktopDirect")),
            );
        }
        if self.task["released"] == true
            || self.task["state"] == "cancelled"
            || !self.task["exerciseKind"].is_null()
        {
            return form.child(self.word("desktopReadOnly"));
        }
        let h = if low {
            51.
        } else if question {
            70.
        } else {
            98.
        };
        form = form.child(
            div()
                .w_full()
                .h(px(h * s))
                .flex_none()
                .child(self.editor.clone()),
        );
        let mut bar = row().justify_between().gap(px(6. * s));
        let connection = text(&self.task["connectionId"]);
        let agent = match connection {
            "gigacode" => self.word(text(&self.task["route"])),
            "codex" => "Codex CLI".into(),
            "qwen" => "Qwen Code".into(),
            "manual" => self.word("manual"),
            _ => connection.into(),
        };
        let agent = match text(&self.task["authorModel"]) {
            "" => agent,
            model => format!("{agent} · {model}"),
        };
        let status = if self.pending == "save" {
            self.word("desktopSave")
        } else if !self.draft_allowed {
            self.word("desktopLocal")
        } else if !self.notice.is_empty() {
            self.word(&self.notice)
        } else {
            String::new()
        };
        let mut info = row()
            .flex_1()
            .gap(px(10. * s))
            .text_size(px(12. * s))
            .text_color(rgb(SUB))
            .overflow_hidden();
        if !compact || status.is_empty() {
            info = info.child(div().truncate().child(agent));
        }
        if !status.is_empty() {
            info = info.child(div().truncate().child(status));
        }
        bar = bar.child(info);
        if !compact {
            bar = bar.child(div().text_color(rgb(SUB)).text_size(px(12. * s)).child(
                if cfg!(target_os = "macos") {
                    "⌘ ↵"
                } else {
                    "Ctrl ↵"
                },
            ));
        }
        let label = self.word(if self.sending() {
            "desktopSending"
        } else if question {
            "answer"
        } else if self.check_recipient {
            "desktopCheckRecipient"
        } else {
            "send"
        });
        let active = self.edits_allowed() && !self.offline;
        let send = button("send", format!("{label}  ↑"), json!({"op":"send"}), s, cx)
            .font_weight(FontWeight::SEMIBOLD)
            .bg(rgb(if active { MINT } else { LINE }))
            .text_color(rgb(if active { SIDE } else { SUB }))
            .hover(|a| a.bg(rgb(0x87edce)).text_color(rgb(SIDE)));
        form.child(bar.child(send))
    }
}

impl Render for Desktop {
    fn render(&mut self, w: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let s = self.scale();
        self.visible_event(w, cx);
        let narrow = self.narrow(w);
        let small = w.viewport_size().width < px(600. * s);
        let low = w.viewport_size().height < px(590. * s);
        let mut root = row()
            .id("workspace")
            .track_focus(&self.workspace_focus)
            .role(Role::Application)
            .aria_label("Stolz AI")
            .font_family(if cfg!(target_os = "macos") {
                ".AppleSystemUIFont"
            } else if cfg!(target_os = "linux") {
                "DejaVu Sans"
            } else {
                "Segoe UI"
            })
            .size_full()
            .bg(rgb(CANVAS))
            .text_color(rgb(FG))
            .text_size(px(15. * s))
            .line_height(px(22. * s))
            .on_key_down(cx.listener(
                |this, e: &KeyDownEvent, w, cx| match e.keystroke.key.as_str() {
                    "n" if this.view.live()
                        && !e.is_held
                        && !e.keystroke.modifiers.alt
                        && !e.keystroke.modifiers.shift
                        && if cfg!(target_os = "macos") {
                            e.keystroke.modifiers.platform && !e.keystroke.modifiers.control
                        } else {
                            e.keystroke.modifiers.control && !e.keystroke.modifiers.platform
                        } =>
                    {
                        if !this.editor.read(cx).focus.is_focused(w)
                            && !this.view.query.read(cx).focus.is_focused(w)
                        {
                            let target = this.view.destination("picker", json!({}));
                            this.do_action(&json!({"op":"new-window","target":target}), w, cx);
                            w.prevent_default();
                            cx.stop_propagation();
                        }
                    }
                    "tab" => {
                        if e.keystroke.modifiers.shift {
                            w.focus_prev(cx)
                        } else {
                            w.focus_next(cx)
                        }
                        w.prevent_default();
                        cx.stop_propagation();
                    }
                    "escape" => {
                        if !this.shutdown.hidden() {
                            this.do_action(&json!({"op":"stop-cancel"}), w, cx);
                            cx.stop_propagation();
                            return;
                        }
                        if this.records.is_some() {
                            this.do_action(&json!({"op":"records-back","full":true}), w, cx);
                            cx.stop_propagation();
                            return;
                        }
                        this.panel = false;
                        this.scale_menu = false;
                        this.system_menu = false;
                        this.view.other_draft = None;
                        this.view.alternative = None;
                        this.quit_after = false;
                        this.close_guard = false;
                        this.resolving = false;
                        this.abandon = None;
                        this.link = None;
                        this.update_editor(cx);
                        cx.notify();
                    }
                    _ => {}
                },
            ));
        if !self.shutdown.hidden() {
            return root.child(self.stop_panel(s, cx));
        }
        if self.words.is_null() {
            // The very first connection may fail before the profile language
            // and the labels are known. Only show actions that work locally.
            let failed = self.offline && self.error != "desktopLoading";
            let mut card = column()
                .w_full()
                .max_w(px(510.))
                .p(px(26.))
                .gap(px(14.))
                .rounded(px(16.))
                .border_1()
                .border_color(rgb(LINE))
                .bg(rgb(SIDE))
                .child(
                    row().gap(px(10.)).child(logo(32.)).child(
                        div()
                            .text_size(px(20.))
                            .font_weight(FontWeight::SEMIBOLD)
                            .child("Stolz AI"),
                    ),
                )
                .child(self.word(if failed {
                    "desktopOffline"
                } else {
                    "desktopLoading"
                }));
            let mut actions = row().flex_wrap().gap(px(6.));
            if failed {
                card = card.child(
                    div()
                        .text_size(px(13.))
                        .text_color(rgb(SUB))
                        .child(self.word("serviceRetry")),
                );
                actions = actions.child(
                    button(
                        "restore",
                        self.word("desktopReconnect"),
                        json!({"op":"reconnect"}),
                        1.,
                        cx,
                    )
                    .bg(rgb(ACTIVE))
                    .text_color(rgb(MINT)),
                );
            }
            actions = actions.child(
                button(
                    "close-window",
                    self.word("trayClose"),
                    json!({"op":"close-window"}),
                    1.,
                    cx,
                )
                .bg(rgb(TILE)),
            );
            return root.justify_center().p(px(18.)).child(card.child(actions));
        }
        if let Some(view) = self.records.as_ref() {
            return root.child(self.record_panel(view, s, cx));
        }
        if (narrow && self.panel) || (!narrow && !self.hide_panel) {
            root = root.child(self.sidebar(narrow, cx));
        }
        if !narrow || !self.panel {
            let mut work = column().flex_1().h_full().child(self.header(w, cx));
            if self.system_menu
                && let Some(panel) = &self.system
            {
                let state = &panel.status;
                let mut options = column()
                    .id("shell-prefs")
                    .overflow_y_scroll()
                    .max_h(w.viewport_size().height * 0.50)
                    .flex_none()
                    .p(px(12. * s))
                    .bg(rgb(SIDE))
                    .gap(px(4. * s));
                options = options.child(
                    row()
                        .justify_between()
                        .child(self.word("trayOptions"))
                        .child(button(
                            "close-system",
                            self.word("close"),
                            json!({"op":"shell-close"}),
                            s,
                            cx,
                        )),
                );
                let mut controls = row()
                    .flex_wrap()
                    .gap(px(5. * s))
                    .child(button(
                        "close-current",
                        self.word("trayClose"),
                        json!({"op":"close-window"}),
                        s,
                        cx,
                    ))
                    .child(button(
                        "exit-client",
                        self.word("trayQuit"),
                        json!({"op":"shell-action","key":"quit"}),
                        s,
                        cx,
                    ));
                if !self.offline {
                    controls = controls.child(
                        button(
                            "stop-service",
                            self.word("desktopStop"),
                            json!({"op":"stop-open"}),
                            s,
                            cx,
                        )
                        .text_color(rgb(AMBER))
                        .border_color(rgb(LINE)),
                    );
                }
                options = options.child(controls.flex_none());
                if self.view.live() {
                    let picker = self.view.destination("picker", json!({}));
                    options = options.child(
                        button(
                            "options-new-window",
                            self.word("newWindow"),
                            json!({"op":"new-window","target":picker}),
                            s,
                            cx,
                        )
                        .text_color(rgb(MINT)),
                    );
                    if w.viewport_size().width < px(520. * s) {
                        let lang = if self.settings["language"] == "en" {
                            "ru"
                        } else {
                            "en"
                        };
                        options = options.child(
                            row()
                                .flex_wrap()
                                .child(
                                    button(
                                        "compact-lang",
                                        lang.to_uppercase(),
                                        json!({"op":"settings","language":lang}),
                                        s,
                                        cx,
                                    )
                                    .aria_label(self.word("language")),
                                )
                                .child(
                                    button(
                                        "compact-scale",
                                        format!("{}%", number(&self.settings["scale"])),
                                        json!({"op":"scale-menu"}),
                                        s,
                                        cx,
                                    )
                                    .aria_label(self.word("scale")),
                                ),
                        );
                    }
                }
                #[cfg(not(target_os = "linux"))]
                for (key, label, on) in [
                    ("tray", self.word("trayEnable"), state.tray),
                    ("notifications", self.word("trayNotify"), state.notify),
                    (
                        "shortcut",
                        format!(
                            "{} · {}",
                            self.word("trayShortcut"),
                            crate::indicator::COMBO
                        ),
                        state.keys,
                    ),
                ] {
                    let display = format!("{}   {label}", if on { "✓" } else { "○" });
                    options = options.child(
                        button(
                            format!("pref-{key}"),
                            display,
                            json!({"op":"shell-action","key":key}),
                            s,
                            cx,
                        )
                        .justify_start()
                        .text_color(rgb(if on { MINT } else { SUB }))
                        .bg(rgb(TILE)),
                    );
                }
                #[cfg(target_os = "linux")]
                if !panel.multiple {
                    options = options.child(
                        div()
                            .text_size(px(13. * s))
                            .text_color(rgb(SUB))
                            .child(state.label("trayNoIcon")),
                    );
                }
                #[cfg(not(target_os = "linux"))]
                for (show, word) in [
                    (state.tray && !panel.supported.tray, "trayNoIcon"),
                    (state.keys && !panel.supported.shortcut, "trayConflict"),
                    (panel.denied, "trayNoAccess"),
                    (state.notify, "trayOs"),
                    (panel.gap, "trayGap"),
                ] {
                    if show {
                        options = options.child(
                            div()
                                .text_size(px(13. * s))
                                .text_color(rgb(SUB))
                                .child(self.word(word)),
                        );
                    }
                }
                work = work.child(options);
            }
            if self.scale_menu {
                let mut sizes = row()
                    .flex_wrap()
                    .justify_end()
                    .px(px(15. * s))
                    .py(px(6. * s))
                    .gap(px(4. * s));
                if !small {
                    sizes = sizes.child(
                        div()
                            .text_size(px(12. * s))
                            .text_color(rgb(SUB))
                            .child(self.word("scale")),
                    )
                }
                for n in [100, 125, 150] {
                    sizes = sizes.child(
                        button(
                            format!("zoom-{n}"),
                            format!("{n}%"),
                            json!({"op":"settings","scale":n}),
                            s,
                            cx,
                        )
                        .bg(rgb(if self.settings["scale"] == n {
                            ACTIVE
                        } else {
                            TILE
                        })),
                    );
                }
                work = work.child(sizes);
            }
            if self.view.alternative.is_some() && !self.close_guard {
                work = work.child(
                    column()
                        .bg(rgb(TILE))
                        .p(px(12. * s))
                        .flex_none()
                        .child(self.word("windowOffer"))
                        .child(
                            row()
                                .flex_wrap()
                                .child(
                                    button(
                                        "notice-window",
                                        self.word("openWindow"),
                                        json!({"op":"open-notice"}),
                                        s,
                                        cx,
                                    )
                                    .text_color(rgb(MINT)),
                                )
                                .child(button(
                                    "notice-stay",
                                    self.word("back"),
                                    json!({"op":"drop-notice"}),
                                    s,
                                    cx,
                                )),
                        ),
                );
            }
            if self.close_guard
                || !self.error.is_empty() && self.view.other_draft.is_none()
                || self.offline
                || self.abandon.is_some()
            {
                let mut alert = column()
                    .id("warning")
                    .overflow_y_scroll()
                    .max_h(w.viewport_size().height * 0.52)
                    .flex_none()
                    .px(px(16. * s))
                    .py(px(10. * s))
                    .bg(rgb(0x392d1e))
                    .gap(px(6. * s))
                    .text_color(rgb(AMBER))
                    .text_size(px(13. * s));
                let warning = self.word(if self.close_guard {
                    if self.unsaved() || self.editor.read(cx).composing() {
                        "desktopUnsaved"
                    } else {
                        "trayBackground"
                    }
                } else if self.abandon.is_some() {
                    "desktopAbandon"
                } else if self.resolving {
                    "clearDraftHelp"
                } else {
                    &self.error
                });
                let mut nav = row().flex_wrap().gap(px(5. * s));
                if self.close_guard {
                    nav = nav.child(button(
                        "stay",
                        self.word("back"),
                        json!({"op":"close-no"}),
                        s,
                        cx,
                    ));
                    if !self.sending() {
                        nav = nav.child(button(
                            "leave",
                            self.word(if self.unsaved() || self.editor.read(cx).composing() {
                                "desktopDiscard"
                            } else {
                                "trayClose"
                            }),
                            json!({"op":"close-yes"}),
                            s,
                            cx,
                        ));
                    }
                } else if self.resolving || self.abandon.is_some() {
                    let (no, yes) = if self.resolving {
                        ("resolve-no", "resolve-yes")
                    } else {
                        ("stay", "abandon")
                    };
                    nav = nav
                        .child(button("keep", self.word("no"), json!({"op":no}), s, cx))
                        .child(button(
                            "discard",
                            self.word("yes"),
                            json!({"op":yes}),
                            s,
                            cx,
                        ))
                        .child(button(
                            "copyDraft",
                            self.word("draftCopy"),
                            json!({"op":"copy","source":"draft"}),
                            s,
                            cx,
                        ));
                } else {
                    if self.offline {
                        nav = nav.child(button(
                            "restore",
                            self.word("desktopReconnect"),
                            json!({"op":"reconnect"}),
                            s,
                            cx,
                        ));
                    }
                    if self.dirty || self.conflict {
                        nav = nav.child(button(
                            "copyDraft",
                            self.word("draftCopy"),
                            json!({"op":"copy","source":"draft"}),
                            s,
                            cx,
                        ));
                    }
                    if self.review_receipt && !self.offline {
                        nav = nav.child(button(
                            "resolve",
                            self.word("clearDraft"),
                            json!({"op":"resolve"}),
                            s,
                            cx,
                        ));
                    }
                    if self.conflict && !self.offline {
                        if !self.view.detached && !self.review_receipt && self.draft_allowed {
                            nav = nav.child(button(
                                "compare",
                                self.word("windowCompare"),
                                json!({"op":"compare"}),
                                s,
                                cx,
                            ));
                        }
                        nav = nav.child(button(
                            "reload",
                            self.word(if self.view.detached {
                                "desktopCurrent"
                            } else {
                                "desktopReopen"
                            }),
                            json!({"op":"reload"}),
                            s,
                            cx,
                        ));
                    }
                    if !self.offline && !self.conflict {
                        nav = nav.child(button(
                            "dismiss",
                            self.word("close"),
                            json!({"op":"dismiss"}),
                            s,
                            cx,
                        ));
                    }
                }
                alert = alert.child(warning).child(nav);
                work = work.child(alert);
            }
            if let Some(other) = &self.view.other_draft {
                work = work.child(self.versions(other, s, cx));
            } else if self.task.is_null()
                && self.view.live()
                && matches!(text(&self.view.target["kind"]), "picker" | "project")
            {
                work = work.child(self.pick_destination(s, cx));
            } else {
                work = work.child(self.conversation(s, small, cx));
                if !self.task.is_null() && self.task["preview"] != true {
                    work = work.child(
                        column()
                            .max_h(w.viewport_size().height * 0.68)
                            .flex_none()
                            .id("composer")
                            .overflow_y_scroll()
                            .px(px(if small { 8. * s } else { 22. * s }))
                            .pb(px(14. * s))
                            .child(self.compose_ui(s, small, low, cx)),
                    );
                }
            }
            root = root.child(work)
        }
        root
    }
}
