#![cfg_attr(
    all(windows, not(test), not(feature = "lab")),
    windows_subsystem = "windows"
)]
mod bundle;
mod editor;
mod indicator;
mod ipc;
mod report;
mod workspace;

use gpui::{prelude::*, *};
use ipc::Options;
use std::{
    cell::Cell,
    rc::Rc,
    time::{Duration, Instant},
};
use workspace::Desktop;

// Some versions of Mesa's software Vulkan driver present only black frames
// on X11. Keep hardware drivers available, letting GPUI use EGL when only
// software rendering is available. Preserve any explicit driver selection.
#[cfg(target_os = "linux")]
fn configure_renderer() {
    use std::{env, os::unix::process::CommandExt, process::Command};
    const CONTROLS: &[&str] = &[
        "VK_DRIVER_FILES", "VK_ICD_FILENAMES", "VK_ADD_DRIVER_FILES",
        "VK_LOADER_DRIVERS_SELECT", "VK_LOADER_DRIVERS_DISABLE", "GPUI_DEVICE_ID",
    ];
    if env::var_os("DISPLAY").is_none_or(|value| value.is_empty())
        || env::var_os("WAYLAND_DISPLAY").is_some_and(|value| !value.is_empty())
        || env::var_os("WAYLAND_SOCKET").is_some()
        || CONTROLS.iter().any(|key| env::var_os(key).is_some())
    {
        return;
    }
    // Limit this choice to the GUI process. Re-exec rather than mutating the
    // environment in a process which may already have native library threads.
    if let Ok(exe) = env::current_exe() {
        let _ = Command::new(exe)
            .args(env::args_os().skip(1))
            .env("VK_LOADER_DRIVERS_DISABLE", "lvp_icd*")
            .env("STOLZ_GUI_RENDERER", "auto")
            .exec();
    }
}

fn main() {
    if std::env::args_os().nth(1).is_some_and(|arg| arg == "--web") {
        bundle::launch(2);
    }
    let Some(options) = Options::from_args() else {
        std::process::exit(64)
    };
    #[cfg(target_os = "linux")]
    configure_renderer();
    let checking = options.smoke;
    #[cfg(feature = "lab")]
    let system = matches!(
        options.scenario.as_str(),
        "shell" | "cycles" | "background" | "quiet" | "windows"
    );
    #[cfg(not(feature = "lab"))]
    let system = cfg!(feature = "portable");
    if !checking || system {
        if !indicator::run(options) {
            std::process::exit(1)
        }
        return;
    }
    // Load the helper while the graphics backend initializes. It waits for the
    // window's first request before connecting to or starting a service.
    let helper = ipc::Worker::new(options.clone());
    let passed = Rc::new(Cell::new(false));
    let outcome = passed.clone();
    gpui_platform::application()
        .with_quit_mode(QuitMode::LastWindowClosed)
        .run(move |cx| {
            let bounds = Bounds::centered(None, size(px(1180.), px(800.)), cx);
            let setup = WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                window_min_size: Some(size(px(420.), px(420.))),
                show: !checking,
                focus: !checking,
                ..Default::default()
            };
            let open = cx.open_window(setup, move |w, cx| {
                w.set_window_title("Stolz AI");
                cx.new(|cx| Desktop::new(options, helper, w, cx))
            });
            cx.spawn(async move |cx| {
                let Ok(handle) = open.await else {
                    cx.update(|cx| cx.quit());
                    return;
                };
                if !checking {
                    outcome.set(true);
                    cx.update(|cx| cx.activate(true));
                    return;
                }
                let start = Instant::now();
                let raw = AnyWindowHandle::from(handle);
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
                    if ready {
                        let rendered = raw
                            .update(cx, |_, w, cx| {
                                w.draw(cx).clear(cx);
                                w.viewport_size().width > px(400.)
                            })
                            .unwrap_or(false);
                        if !rendered {
                            continue;
                        }
                        #[cfg(feature = "lab")]
                        {
                            // Signal readiness after drawing with the focused editor.
                            // Exclude screenshot generation, cleanup and process exit.
                            println!("STOLZ_READY");
                            let folder = handle
                                .update(cx, |this, _, _| this.options.lab.clone())
                                .ok()
                                .flatten();
                            if let Some(folder) = folder {
                                let saved = raw.update(cx, |_, w, _| {
                                    w.render_to_image().ok().is_some_and(|im| {
                                        im.save(folder.join("desktop.png")).is_ok()
                                    })
                                });
                                if !matches!(saved, Ok(true)) {
                                    break;
                                }
                                if let Err(failure) = workspace::lab::run(handle, &folder, cx).await
                                {
                                    eprintln!("Scenario stopped: {failure}");
                                    break;
                                }
                            }
                        }
                        outcome.set(true);
                        break;
                    }
                }
                cx.update(|cx| cx.quit());
            })
            .detach();
        });
    if !passed.get() {
        std::process::exit(1)
    }
}
