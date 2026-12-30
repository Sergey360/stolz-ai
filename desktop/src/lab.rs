//! Test-only keyboard driver. The companion process requires an in-memory
//! fixture service. The regular bundle does not accept lab arguments.
use super::*;
use std::path::Path;
use std::time::Instant;

type Check<T = ()> = Result<T, &'static str>;
type Handle = WindowHandle<Desktop>;

async fn wait(cx: &mut AsyncApp, ms: u64) {
    cx.background_executor()
        .timer(Duration::from_millis(ms))
        .await;
}

async fn until(
    handle: Handle,
    cx: &mut AsyncApp,
    reason: &'static str,
    mut ready: impl FnMut(&Desktop, &App) -> bool,
) -> Check {
    let now = Instant::now();
    loop {
        let (ok, failure) = handle
            .update(cx, |state, _, cx| {
                (
                    ready(state, cx),
                    state.offline || state.conflict || !state.error.is_empty(),
                )
            })
            .map_err(|_| "window")?;
        if failure {
            return Err(reason);
        }
        if ok {
            return Ok(());
        }
        if now.elapsed() > Duration::from_secs(10) {
            return Err(reason);
        }
        wait(cx, 12).await;
    }
}

fn action(handle: Handle, cx: &mut AsyncApp, data: Value) -> Check {
    handle
        .update(cx, |state, w, cx| state.do_action(&data, w, cx))
        .map_err(|_| "action")
}

fn paint(handle: Handle, cx: &mut AsyncApp) -> Check {
    AnyWindowHandle::from(handle)
        .update(cx, |_, w, cx| w.draw(cx).clear(cx))
        .map_err(|_| "frame")
}

fn snapshot(handle: Handle, cx: &mut AsyncApp, folder: &Path, name: &str) -> Check {
    paint(handle, cx)?;
    AnyWindowHandle::from(handle)
        .update(cx, |_, w, _| {
            let im = w.render_to_image().map_err(|_| "offscreen")?;
            im.save(folder.join(name)).map_err(|_| "png")
        })
        .map_err(|_| "capture")?
}

fn stroke(handle: Handle, cx: &mut AsyncApp, key: Keystroke) -> Check {
    let handled = AnyWindowHandle::from(handle)
        .update(cx, |_, w, cx| w.dispatch_keystroke(key, cx))
        .map_err(|_| "key target")?;
    if !handled {
        return Err("key unhandled");
    }
    Ok(())
}

fn press(handle: Handle, cx: &mut AsyncApp, name: &'static str) -> Check {
    stroke(handle, cx, Keystroke::parse(name).map_err(|_| "binding")?)
}

fn check_text(handle: Handle, cx: &mut AsyncApp, expected: &str) -> Check {
    let ok = handle
        .update(cx, |d, _, cx| d.editor.read(cx).value == expected)
        .map_err(|_| "input")?;
    if !ok {
        return Err("input mismatch");
    }
    Ok(())
}

fn focus(handle: Handle, cx: &mut AsyncApp) -> Check {
    handle
        .update(cx, |d, w, cx| {
            let field = d.editor.read(cx).focus.clone();
            w.focus(&field, cx)
        })
        .map_err(|_| "focus")?;
    paint(handle, cx)
}

fn type_char(handle: Handle, cx: &mut AsyncApp, ch: char) -> Check {
    let t = ch.to_string();
    let key = Keystroke {
        key: t.clone(),
        key_char: Some(t),
        ..Default::default()
    };
    stroke(handle, cx, key)
}

fn send_key() -> &'static str {
    if cfg!(target_os = "macos") {
        "cmd-enter"
    } else {
        "ctrl-enter"
    }
}

async fn ready(handle: Handle, cx: &mut AsyncApp, reason: &'static str) -> Check {
    until(handle, cx, reason, |d, _| {
        d.pending.is_empty() && d.deferred.is_none() && d.draft_loaded
    })
    .await
}

async fn layout(handle: Handle, cx: &mut AsyncApp, folder: &Path) -> Check<Value> {
    let raw = AnyWindowHandle::from(handle);
    let initial = "Сравни с прошлой неделей";
    let (selected, other) = handle
        .update(cx, |d, _, _| {
            let other = d
                .cards
                .iter()
                .find(|r| r["id"] != d.task["id"])
                .map(|r| r["id"].clone());
            (d.task["id"].clone(), other)
        })
        .map_err(|_| "fixture")?;
    let other = other.ok_or("second task")?;
    focus(handle, cx)?;
    press(handle, cx, "tab")?;
    paint(handle, cx)?;
    if !handle
        .update(cx, |d, w, cx| {
            w.focused(cx).is_some() && !d.editor.read(cx).focus.is_focused(w)
        })
        .unwrap_or(false)
    {
        return Err("tab");
    }
    press(handle, cx, "shift-tab")?;
    paint(handle, cx)?;
    if !handle
        .update(cx, |d, w, cx| d.editor.read(cx).focus.is_focused(w))
        .unwrap_or(false)
    {
        return Err("shift tab");
    }
    press(handle, cx, "enter")?;
    for ch in "Дополнение 📝".chars() {
        type_char(handle, cx, ch)?;
    }
    press(handle, cx, "backspace")?;
    press(
        handle,
        cx,
        if cfg!(target_os = "macos") {
            "cmd-z"
        } else {
            "ctrl-z"
        },
    )?;
    let expected = format!("{initial}\nДополнение 📝");
    check_text(handle, cx, &expected)?;
    // Switch as a save is being launched. The original task must keep this draft.
    action(handle, cx, json!({"op":"select","id":other}))?;
    ready(handle, cx, "switch").await?;
    check_text(handle, cx, "")?;
    action(handle, cx, json!({"op":"select","id":selected}))?;
    ready(handle, cx, "return").await?;
    check_text(handle, cx, &expected)?;
    for (n, lang, wide, high, name) in [
        (125, "en", 1180., 800., "en-125.png"),
        (150, "ru", 840., 650., "ru-150.png"),
        (150, "en", 425., 426., "small-150.png"),
        (100, "ru", 1180., 800., "restored.png"),
    ] {
        raw.update(cx, |_, w, _| w.resize(size(px(wide), px(high))))
            .map_err(|_| "resize")?;
        action(
            handle,
            cx,
            json!({"op":"settings","scale":n,"language":lang}),
        )?;
        ready(handle, cx, "settings").await?;
        wait(cx, 70).await;
        if !handle
            .update(cx, |d, _, _| {
                d.settings["scale"] == n && d.settings["language"] == lang
            })
            .unwrap_or(false)
        {
            return Err("scale or language");
        }
        check_text(handle, cx, &expected)?;
        snapshot(handle, cx, folder, name)?;
    }
    let link = handle
        .update(cx, |d, _, _| {
            d.result
                .iter()
                .position(|v| matches!(v, report::Block::Link(_)))
        })
        .ok()
        .flatten()
        .ok_or("link")?;
    action(handle, cx, json!({"op":"preview-link","index":link}))?;
    if !handle
        .update(cx, |d, _, _| {
            d.link.as_deref() == Some("https://example.org/report")
        })
        .unwrap_or(false)
    {
        return Err("display URL");
    }
    // Never open a browser on the developer's desktop from a test.
    action(handle, cx, json!({"op":"close-link"}))?;
    let final_body = format!("{expected}!");
    focus(handle, cx)?;
    type_char(handle, cx, '!')?;
    handle
        .update(cx, |d, w, cx| d.save(w, cx))
        .map_err(|_| "save")?;
    press(handle, cx, send_key())?;
    until(handle, cx, "send after saving", |d, _| {
        d.draft_loaded && d.task["queued"] == json!([final_body])
    })
    .await?;
    check_text(handle, cx, "")?;
    snapshot(handle, cx, folder, "delivered.png")?;
    Ok(
        json!({"tab":true,"restore":true,"sentOnce":true,"scales":[100,125,150],"languages":["ru","en"]}),
    )
}

async fn stress(handle: Handle, cx: &mut AsyncApp, folder: &Path) -> Check<Value> {
    if !handle
        .update(cx, |d, _, _| {
            d.event_total == 10_000 && d.cards.len() == 120 && d.events.len() == 60
        })
        .unwrap_or(false)
    {
        return Err("size");
    }
    for _ in 0..8 {
        let offset = handle.update(cx, |d, _, _| d.offset).map_err(|_| "tasks")?;
        action(handle, cx, json!({"op":"tasks","offset":offset}))?;
        ready(handle, cx, "next page").await?;
        paint(handle, cx)?;
    }
    let unique = handle
        .update(cx, |d, _, _| {
            d.cards
                .iter()
                .map(|r| text(&r["id"]))
                .collect::<std::collections::BTreeSet<_>>()
                .len()
        })
        .map_err(|_| "task identities")?;
    if unique != 1000 {
        return Err("task count");
    }
    action(handle, cx, json!({"op":"activity"}))?;
    let mut before = handle
        .update(cx, |d, _, _| number(&d.events[0]["n"]))
        .map_err(|_| "recent events")?;
    for _ in 0..3 {
        action(handle, cx, json!({"op":"events","before":before}))?;
        ready(handle, cx, "older events").await?;
        let cursor = handle
            .update(cx, |d, _, _| {
                d.event_page
                    .as_ref()
                    .and_then(|v| v.first())
                    .map(|r| number(&r["n"]))
            })
            .ok()
            .flatten()
            .ok_or("page")?;
        if cursor >= before {
            return Err("repeated page");
        }
        before = cursor;
    }
    snapshot(handle, cx, folder, "stress.png")?;
    action(handle, cx, json!({"op":"latest"}))?;
    focus(handle, cx)?;
    type_char(handle, cx, '?')?;
    check_text(handle, cx, "Сравни с прошлой неделей?")?;
    until(handle, cx, "save under stress", |d, _| !d.dirty).await?;
    Ok(json!({"uniqueTasks":unique,"events":10000,"pageSize":60,"previousPages":3}))
}

async fn stream(handle: Handle, cx: &mut AsyncApp, folder: &Path) -> Check<Value> {
    focus(handle, cx)?;
    let mut expected = "Сравни с прошлой неделей".to_string();
    std::fs::write(folder.join("ready"), b"1").map_err(|_| "signal")?;
    let start = Instant::now();
    let mut samples = Vec::new();
    let mut progress = Vec::new();
    for (i, ch) in " добавь разбивку по дням 📝"
        .chars()
        .cycle()
        .take(200)
        .enumerate()
    {
        let deadline = Duration::from_millis(285 * i as u64);
        if let Some(duration) = deadline.checked_sub(start.elapsed()) {
            cx.background_executor().timer(duration).await;
        }
        let input = Instant::now();
        type_char(handle, cx, ch)?;
        paint(handle, cx)?;
        let ms = input.elapsed().as_secs_f64() * 1000.;
        expected.push(ch);
        check_text(handle, cx, &expected)?;
        samples.push(ms);
        if matches!(i, 35 | 70 | 110 | 150 | 190) {
            let count = handle
                .update(cx, |d, _, _| d.event_total)
                .map_err(|_| "progress")?;
            if count <= progress.last().copied().unwrap_or(300) {
                return Err("starved stream");
            }
            progress.push(count)
        }
    }
    until(handle, cx, "question", |d, _| {
        d.draft_loaded && !d.answers.is_empty() && d.event_total == 901
    })
    .await?;
    check_text(handle, cx, "")?;
    action(handle, cx, json!({"op":"choice","index":1}))?;
    focus(handle, cx)?;
    type_char(handle, cx, '!')?;
    snapshot(handle, cx, folder, "question.png")?;
    press(handle, cx, send_key())?;
    until(handle, cx, "confirmed answer", |d, cx| {
        d.draft_loaded
            && d.answers.is_empty()
            && d.editor.read(cx).value == expected
            && list(&d.task["decisions"])
                .iter()
                .any(|v| text(v).contains("Месяц"))
    })
    .await?;
    snapshot(handle, cx, folder, "after.png")?;
    Ok(
        json!({"eventCountAtQuestion":901,"times":samples,"progress":progress,"answer":true,"draft":true}),
    )
}

async fn remove_confirm(handle: Handle, cx: &mut AsyncApp) -> Check {
    let key = handle
        .update(cx, |d, _, _| d.records.as_ref().map(|t| t["token"].clone()))
        .map_err(|_| "window")?
        .ok_or("no preview")?;
    if !key.is_string() {
        return Err("blocked");
    }
    action(handle, cx, json!({"op":"records-confirm","token":key}))?;
    until(handle, cx, "delete", |d, _| {
        d.records.is_none() && d.pending.is_empty() && !d.pending_activation
    })
    .await
}

async fn removal(handle: Handle, cx: &mut AsyncApp, folder: &Path) -> Check<Value> {
    let (here, staged, erase) = handle
        .update(cx, |d, _, _| {
            (
                d.task["id"].clone(),
                d.cards
                    .iter()
                    .find(|r| r["id"] != d.task["id"])
                    .map(|r| r["id"].clone()),
                d.settings["language"] == "en",
            )
        })
        .map_err(|_| "start")?;
    let staged = staged.ok_or("fixture")?;
    action(
        handle,
        cx,
        json!({"op":"remove-preview","id":here,"node":""}),
    )?;
    until(handle, cx, "task preview", |d, _| d.records.is_some()).await?;
    snapshot(handle, cx, folder, "delete.png")?;
    press(handle, cx, "escape")?;
    ready(handle, cx, "back").await?;
    check_text(handle, cx, "Сравни с прошлой неделей")?;
    action(handle, cx, json!({"op":"select","id":staged}))?;
    until(handle, cx, "plan target", |d, _| {
        d.task["id"] == staged && d.draft_loaded && d.pending.is_empty()
    })
    .await?;
    action(handle, cx, json!({"op":"records-plan"}))?;
    until(handle, cx, "plan", |d, _| d.records.is_some()).await?;
    snapshot(handle, cx, folder, "plan.png")?;
    let child = handle
        .update(cx, |d, _, _| d.task["focus"].clone())
        .map_err(|_| "focus")?;
    if !child.is_string() {
        return Err("fixture focus");
    }
    let preview = json!({"op":"remove-preview","id":staged,"node":child});
    action(handle, cx, preview.clone())?;
    until(handle, cx, "child preview", |d, _| {
        d.records
            .as_ref()
            .is_some_and(|v| v["historyChoice"] == true)
    })
    .await?;
    action(handle, cx, json!({"op":"records-back"}))?;
    action(handle, cx, preview)?;
    until(handle, cx, "reload", |d, _| {
        d.pending.is_empty()
            && d.records
                .as_ref()
                .is_some_and(|v| v["historyChoice"] == true)
    })
    .await?;
    if erase {
        action(handle, cx, json!({"op":"records-choice"}))?;
    }
    snapshot(handle, cx, folder, "subtask.png")?;
    remove_confirm(handle, cx).await?;
    until(handle, cx, "preserve parent", |d, _| {
        d.task["id"] == staged
            && d.task["state"] == "paused"
            && list(&d.task["stages"]).len() == 1
            && list(&d.task["previous"]).is_empty() == erase
            && d.draft_loaded
    })
    .await?;
    if !erase {
        action(handle, cx, json!({"op":"records-plan"}))?;
        action(
            handle,
            cx,
            json!({"op":"earlier-stage","id":staged,"node":child}),
        )?;
        until(handle, cx, "read only", |d, _| {
            d.records
                .as_ref()
                .is_some_and(|v| v["mode"] == "previous" && !text(&v["result"]).is_empty())
        })
        .await?;
        snapshot(handle, cx, folder, "previous.png")?;
        action(handle, cx, json!({"op":"records-back","full":true}))?;
        ready(handle, cx, "return").await?;
    }
    action(
        handle,
        cx,
        json!({"op":"remove-preview","id":here,"node":""}),
    )?;
    until(handle, cx, "task delete", |d, _| d.records.is_some()).await?;
    remove_confirm(handle, cx).await?;
    until(handle, cx, "keep selected", |d, _| {
        d.task["id"] == staged && !d.cards.iter().any(|r| r["id"] == here)
    })
    .await?;
    action(
        handle,
        cx,
        json!({"op":"remove-preview","id":staged,"node":""}),
    )?;
    until(handle, cx, "current delete", |d, _| d.records.is_some()).await?;
    remove_confirm(handle, cx).await?;
    until(handle, cx, "no dangling dialog", |d, cx| {
        d.task.is_null() && d.cards.is_empty() && d.editor.read(cx).value.is_empty()
    })
    .await?;
    Ok(json!({"root":true,"historyKept":!erase,"child":true,"cancel":true}))
}

// PF07 uses the same timed keyboard and scroll workload on two private
// surfaces. Force offscreen presentation once per second in both clients.
async fn graphics(handle: Handle, cx: &mut AsyncApp, folder: &Path) -> Check<Value> {
    let count = handle
        .update(cx, |d, _, _| {
            if d.options.scenario == "graphics-short" {
                12_u32
            } else {
                600
            }
        })
        .map_err(|_| "graphics mode")?;
    let raw = AnyWindowHandle::from(handle);
    focus(handle, cx)?;
    let position = point(px(120.), px(420.));
    raw.update(cx, |_, w, cx| w.simulate_mouse_move(position, cx))
        .map_err(|_| "mouse")?;
    std::fs::write(folder.join("ready"), b"1").map_err(|_| "graphics ready")?;
    let wait_start = Instant::now();
    while !folder.join("go").exists() {
        if wait_start.elapsed() > Duration::from_secs(60) {
            return Err("graphics start timeout");
        }
        wait(cx, 20).await;
    }
    let anchor = Instant::now();
    let mut expected = "Сравни с прошлой неделей".to_string();
    let scroll = handle
        .update(cx, |d, _, _| d.lab_rail.clone())
        .map_err(|_| "sidebar")?;
    let mut accepted = 0;
    for n in 0..count {
        if let Some(duration) = Duration::from_secs(u64::from(n)).checked_sub(anchor.elapsed()) {
            cx.background_executor().timer(duration).await;
        }
        let ch = if n % 6 == 0 { ' ' } else { 'а' };
        type_char(handle, cx, ch)?;
        expected.push(ch);
        let direction = if n % 10 < 5 { -96. } else { 96. };
        if raw
            .update(cx, |_, w, cx| {
                let before = scroll.offset().y;
                w.dispatch_event(
                    PlatformInput::Scroll(ScrollEvent {
                        position,
                        delta: ScrollDelta::Pixels(point(px(0.), px(direction))),
                        touch_phase: TouchPhase::Moved,
                        ..Default::default()
                    }),
                    cx,
                );
                w.draw(cx).clear(cx);
                w.render_to_image().map_err(|_| "graphics frame")?;
                Ok::<bool, &'static str>(scroll.offset().y != before)
            })
            .map_err(|_| "scroll")??
        {
            accepted += 1
        }
        check_text(handle, cx, &expected)?;
    }
    if let Some(duration) = Duration::from_secs(u64::from(count)).checked_sub(anchor.elapsed()) {
        cx.background_executor().timer(duration).await;
    }
    std::fs::write(folder.join("rest"), b"1").map_err(|_| "graphics idle")?;
    let wait_start = Instant::now();
    while !folder.join("stop").exists() {
        if wait_start.elapsed() > Duration::from_secs(675) {
            return Err("graphics idle timeout");
        }
        wait(cx, 1000).await;
    }
    ready(handle, cx, "graphics refresh").await?;
    check_text(handle, cx, &expected)?;
    let seen = handle
        .update(cx, |d, _, _| d.event_total)
        .map_err(|_| "graphics events")?;
    Ok(json!({"keys":count,"scrolls":accepted,"events":seen}))
}

pub async fn run(handle: Handle, folder: &Path, cx: &mut AsyncApp) -> Check {
    let (scenario, access, tree, scale) = handle
        .update(cx, |d, w, _| {
            (
                d.options.scenario.clone(),
                w.is_a11y_enabled(),
                w.is_a11y_active(),
                w.scale_factor(),
            )
        })
        .map_err(|_| "accessibility")?;
    let mut metrics = match scenario.as_str() {
        "layout" => layout(handle, cx, folder).await?,
        "removal" => removal(handle, cx, folder).await?,
        "stream" => stream(handle, cx, folder).await?,
        "stress" => stress(handle, cx, folder).await?,
        "graphics" | "graphics-short" => graphics(handle, cx, folder).await?,
        "idle" => {
            std::fs::write(folder.join("ready"), b"1").map_err(|_| "idle signal")?;
            let start = Instant::now();
            while !folder.join("stop").exists() {
                if start.elapsed() > Duration::from_secs(650) {
                    return Err("idle timeout");
                }
                wait(cx, 1000).await;
            }
            ready(handle, cx, "idle refresh").await?;
            check_text(handle, cx, "Сравни с прошлой неделей")?;
            json!({"retained":true})
        }
        _ => json!({}),
    };
    metrics["accessibilitySupport"] = json!(access);
    metrics["assistiveTechnologyActive"] = json!(tree);
    metrics["devicePixelRatio"] = json!(scale);
    std::fs::write(folder.join("metrics.json"), metrics.to_string())
        .map_err(|_| "write metrics")?;
    Ok(())
}

// All commands below require an isolated --scenario windows lab profile.
// Only fixture selectors, never shell commands or arbitrary file names.
pub fn window_info(handle: Handle, cx: &mut AsyncApp) -> Check<Value> {
    handle.update(cx, |d, _, cx| json!({
        "number":d.view.header["number"], "target":d.view.target, "id":d.task["id"],
        "preview":d.task["preview"], "node":d.task["focus"], "question":d.task["question"]["id"],
        "pending":d.pending,"ready":!d.words.is_null() && (d.address.is_empty() || d.draft_loaded),
        "items":d.view.project.iter().map(|t| &t["id"]).collect::<Vec<_>>(),
        "text":d.editor.read(cx).value,"query":d.view.query.read(cx).value,
        "error":d.error,"conflict":d.conflict,"detached":d.view.detached,
        "other":d.view.other_draft,"dirty":d.dirty,"guard":d.close_guard,
        "draft":d.draft_revision,"offline":d.offline,"scale":d.settings["scale"],
        "composing":d.editor.read(cx).composing(), "stopHidden":d.shutdown.hidden(),
        "reviewStop":matches!(d.shutdown, StopScreen::Review {..}),
        "blockedStop":matches!(d.shutdown, StopScreen::Draft),
        "language":d.settings["language"],"offer":d.view.alternative.is_some()
    })).map_err(|_|"window state")
}

pub fn window_step(handle: Handle, cx: &mut AsyncApp, op: &str, folder: &Path) -> Check {
    match op {
        "paint" => {
            paint(handle, cx)?;
            if !handle
                .update(cx, |_, w, _| w.viewport_size().width > px(400.))
                .unwrap_or(false)
            {
                return Err("unrendered lab window");
            }
            Ok(())
        }
        "keyboard" => {
            focus(handle, cx)?;
            press(handle, cx, "tab")?;
            paint(handle, cx)?;
            press(
                handle,
                cx,
                if cfg!(target_os = "macos") {
                    "cmd-n"
                } else {
                    "ctrl-n"
                },
            )
        }
        "current" | "group" | "blank" | "choose" | "stage" => {
            let payload = handle
                .update(cx, |d, _, _| {
                    let key = &d.task["projectKey"];
                    let target = match op {
                        "current" => d.view.target.clone(),
                        "group" => d.view.destination("project", json!({"project":key})),
                        "choose" => d
                            .view
                            .destination("project", json!({"project":d.projects[0]["key"]})),
                        "stage" => d.view.destination(
                            "stage",
                            json!({
                                "project":key,"id":d.task["id"],"node":d.task["stages"][1]["id"]
                            }),
                        ),
                        _ => d.view.destination("picker", json!({})),
                    };
                    json!({"op":if op=="choose" {"window-go"} else {"new-window"},"target":target})
                })
                .map_err(|_| "fixture destination")?;
            action(handle, cx, payload)
        }
        "type" => {
            focus(handle, cx)?;
            type_char(handle, cx, '!')
        }
        "search" => {
            paint(handle, cx)?;
            type_char(handle, cx, 'А')
        }
        "narrow" => AnyWindowHandle::from(handle)
            .update(cx, |_, w, _| w.resize(size(px(440.), px(670.))))
            .map_err(|_| "narrow"),
        "save" => handle
            .update(cx, |d, w, cx| d.save(w, cx))
            .map_err(|_| "save"),
        "sync" => handle
            .update(cx, |d, w, cx| d.show_event(None, w, cx))
            .map_err(|_| "sync"),
        "compose-mark" | "late-mark" | "compose-end" => {
            focus(handle, cx)?;
            handle.update(cx, |d, w, cx| {
                if op == "late-mark" {
                    // Input arrives after the close click but before Windows parks the view.
                    d.do_action(&json!({"op":"close-window"}), w, cx);
                }
                d.editor.update(cx, |editor, cx| {
                    if op == "compose-end" {
                        editor.unmark_text(w, cx);
                    } else {
                        editor.replace_and_mark_text_in_range(None, "я", None, w, cx);
                    }
                });
            }).map_err(|_| "composition")
        }
        "disconnect" => handle.update(cx, |d, _, cx| d.lost(cx)).map_err(|_| "disconnect"),
        "close-window" | "stop-open" | "stop-cancel" | "stop-confirm"
        | "compare" | "keep-local" | "reload" | "close-no" | "close-yes" | "open-notice"
        | "records-plan" | "records-back" | "send" => action(handle, cx, json!({"op":op})),
        _ if op.starts_with("select-") => {
            let key = &op[7..];
            if key.len() != 32 || !key.bytes().all(|b| b.is_ascii_hexdigit()) {
                return Err("invalid task");
            }
            action(handle, cx, json!({"op":"select","id":key}))
        }
        "shot" | "compact" | "picker" | "clash" | "blocked" | "stages" => {
            let id = window_info(handle, cx)?["number"]
                .as_u64()
                .ok_or("window number")?;
            snapshot(handle, cx, folder, &format!("{op}-{id}.png"))
        }
        _ => Err("window command"),
    }
}
