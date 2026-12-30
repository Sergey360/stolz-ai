//! Window identification, destination picker and explicit draft choices.
use super::*;

pub(super) struct Hint(pub(super) String);

impl Render for Hint {
    fn render(&mut self, _: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        div()
            .rounded_md()
            .px_3()
            .py_2()
            .bg(rgb(TILE))
            .border_1()
            .border_color(rgb(LINE))
            .text_color(rgb(FG))
            .text_size(px(13.))
            .child(self.0.clone())
    }
}

fn outbound(n: f32, new: bool) -> impl IntoElement {
    canvas(
        |_, _, _| (),
        move |b, _, w, _| {
            let p = |x: f32, y: f32| {
                b.origin + point(b.size.width * (x / 24.), b.size.height * (y / 24.))
            };
            let mut path = PathBuilder::stroke(px(n / 10.6));
            path.move_to(p(11., 5.));
            path.line_to(p(3., 5.));
            path.line_to(p(3., 21.));
            path.line_to(p(19., 21.));
            path.line_to(p(19., 13.));
            if new {
                path.move_to(p(17., 1.));
                path.line_to(p(17., 11.));
                path.move_to(p(12., 6.));
                path.line_to(p(22., 6.));
            } else {
                path.move_to(p(9., 15.));
                path.line_to(p(21., 3.));
                path.move_to(p(13., 3.));
                path.line_to(p(21., 3.));
                path.line_to(p(21., 11.));
            }
            if let Ok(path) = path.build() {
                w.paint_path(path, rgb(if new { MINT } else { SUB }));
            }
        },
    )
    .size(px(n))
    .flex_none()
}

impl Desktop {
    pub(super) fn badge(&self, s: f32) -> Stateful<Div> {
        let n = number(&self.view.header["number"]);
        let colors = [0x087c67, 0x536fd2, 0xa65921, 0x9154b8, 0x1676a2, 0xbc4679];
        let caption = format!("{} {n}", self.word("windowNumber"));
        div()
            .id("window-number")
            .flex()
            .flex_none()
            .items_center()
            .justify_center()
            .min_w(px(25. * s))
            .h(px(25. * s))
            .px(px(6. * s))
            .rounded(px(7. * s))
            .bg(rgb(colors[n.saturating_sub(1) as usize % colors.len()]))
            .text_color(rgb(0xffffff))
            .text_size(px(14. * s))
            .font_weight(FontWeight::BOLD)
            .aria_label(caption.clone())
            .tooltip(move |_, cx| cx.new(|_| Hint(caption.clone())).into())
            .child(n.to_string())
    }

    pub(super) fn open_in(
        &self,
        id: impl Into<SharedString>,
        target: Value,
        name: &str,
        cx: &Context<Self>,
    ) -> Stateful<Div> {
        let s = self.scale();
        let new = target["kind"] == "picker";
        let label = self.word(if new { "newWindow" } else { "openWindow" });
        let caption = if name.is_empty() {
            label.clone()
        } else {
            format!("{label} · {name}")
        };
        button(
            id,
            String::new(),
            json!({"op":"new-window","target":target}),
            s,
            cx,
        )
        .aria_label(caption)
        .flex_none()
        .px(px(7. * s))
        .py(px(7. * s))
        .tooltip(move |_, cx| cx.new(|_| Hint(label.clone())).into())
        .child(outbound(if new { 17. * s } else { 15. * s }, new))
    }

    pub(super) fn pick_destination(&self, s: f32, cx: &Context<Self>) -> Stateful<Div> {
        let picker = self.view.target["kind"] == "picker";
        let mut area = column()
            .id(if picker {
                "choose-project"
            } else {
                "choose-task"
            })
            .flex_1()
            .overflow_y_scroll()
            .p(px(20. * s));
        let mut body = column()
            .gap(px(10. * s))
            .w_full()
            .max_w(px(740. * s))
            .mx_auto()
            .flex_none();
        let mut projects = Vec::new();
        for row in self
            .projects
            .iter()
            .chain(self.cards.iter())
            .chain(self.view.project.iter())
        {
            let (key, name) = if row["key"].is_string() {
                (text(&row["key"]), text(&row["name"]))
            } else {
                (text(&row["projectKey"]), text(&row["projectName"]))
            };
            if !key.is_empty() && !projects.iter().any(|(k, _)| *k == key) {
                projects.push((key, name))
            }
        }
        let title = |label: String| {
            div()
                .font_weight(FontWeight::SEMIBOLD)
                .text_size(px(21. * s))
                .line_height(px(28. * s))
                .child(label)
        };
        if picker {
            body = body.child(title(self.word("windowSelect"))).child(
                div()
                    .flex_none()
                    .h(px(52. * s))
                    .p(px(8. * s))
                    .bg(rgb(SIDE))
                    .rounded_md()
                    .border_1()
                    .border_color(rgb(LINE))
                    .child(self.view.query.clone()),
            );
            let query = self.view.query.read(cx).value.trim().to_lowercase();
            let mut matches = 0;
            for (key, name) in projects {
                if !name.to_lowercase().contains(&query) {
                    continue;
                }
                matches += 1;
                let dest = self.view.destination("project", json!({"project":key}));
                let last = self.cards.iter().find(|item| item["projectKey"] == key);
                let mut group = column()
                    .gap(px(5. * s))
                    .flex_none()
                    .bg(rgb(TILE))
                    .rounded_md();
                group = group.child(
                    row()
                        .child(
                            button(
                                format!("choose-{key}"),
                                name.to_owned(),
                                json!({"op":"window-go","target":dest}),
                                s,
                                cx,
                            )
                            .flex_1()
                            .justify_start()
                            .text_color(rgb(FG)),
                        )
                        .child(self.open_in(format!("separate-{key}"), dest, name, cx)),
                );
                if let Some(task) = last {
                    group = group.child(
                        div()
                            .px(px(12. * s))
                            .pb(px(10. * s))
                            .text_size(px(13. * s))
                            .text_color(rgb(SUB))
                            .child(short(text(&task["goal"]), 96)),
                    );
                }
                body = body.child(group);
            }
            if matches == 0 {
                body = body.child(self.word("empty"));
            }
        } else {
            let key = text(&self.view.target["project"]);
            let name = projects
                .iter()
                .find(|(k, _)| *k == key)
                .map(|p| p.1)
                .unwrap_or("");
            let picker = self.view.destination("picker", json!({}));
            body = body
                .child(
                    row()
                        .flex_wrap()
                        .child(button(
                            "all-projects",
                            self.word("projects"),
                            json!({"op":"window-go","target":picker}),
                            s,
                            cx,
                        ))
                        .child(self.open_in("project-here", self.view.target.clone(), name, cx)),
                )
                .child(title(format!("{} · {name}", self.word("windowProject"))));
            if self.projects.iter().any(|p| p["key"] == key) {
                body = body.child(
                    button(
                        "project-create",
                        self.word("desktopExplain"),
                        json!({"op":"compose","key":key}),
                        s,
                        cx,
                    )
                    .text_color(rgb(MINT))
                    .bg(rgb(ACTIVE))
                    .justify_start(),
                );
            }
            for item in &self.view.project {
                let id = text(&item["id"]);
                let dest = self
                    .view
                    .destination("task", json!({"id":id,"project":key}));
                let goal = short(text(&item["goal"]), 150);
                let branch = text(&item["branch"]);
                let title = if branch.is_empty() {
                    goal.clone()
                } else {
                    format!("{branch} · {goal}")
                };
                body = body.child(
                    row()
                        .flex_none()
                        .bg(rgb(TILE))
                        .rounded_md()
                        .child(
                            button(
                                format!("choose-{id}"),
                                title,
                                json!({"op":"window-go","target":dest}),
                                s,
                                cx,
                            )
                            .flex_1()
                            .min_w_0()
                            .justify_start()
                            .text_color(rgb(FG)),
                        )
                        .child(self.open_in(format!("separate-{id}"), dest, &goal, cx)),
                );
            }
            if self.view.more {
                body = body.child(button(
                    "project-more",
                    self.word("more"),
                    json!({"op":"project-items","offset":self.view.project.len()}),
                    s,
                    cx,
                ));
            }
        }
        area = area.child(body);
        area
    }

    pub(super) fn versions(&self, other: &Value, s: f32, cx: &Context<Self>) -> Stateful<Div> {
        let label = |key| {
            div()
                .text_color(rgb(MINT))
                .font_weight(FontWeight::SEMIBOLD)
                .child(self.word(key))
        };
        let body = |v: String| div().p(px(10. * s)).bg(rgb(SIDE)).rounded_md().child(v);
        let mut controls = row().flex_wrap().gap(px(6. * s));
        if other["unknown"] != true {
            controls = controls.child(
                button(
                    "keep-my-text",
                    self.word("windowKeep"),
                    json!({"op":"keep-local"}),
                    s,
                    cx,
                )
                .bg(rgb(ACTIVE)),
            );
        }
        controls = controls
            .child(button(
                "use-saved",
                self.word("desktopReopen"),
                json!({"op":"reload"}),
                s,
                cx,
            ))
            .child(button(
                "close-versions",
                self.word("back"),
                json!({"op":"close-comparison"}),
                s,
                cx,
            ));
        column()
            .id("versions")
            .overflow_y_scroll()
            .p(px(16. * s))
            .gap(px(10. * s))
            .flex_1()
            .child(label("windowMyDraft"))
            .child(body(self.readable_draft(self.body(cx))))
            .child(label("windowOtherDraft"))
            .child(body(self.readable_draft(text(&other["body"]).to_owned())))
            .child(controls)
    }
}
