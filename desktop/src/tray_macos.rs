//! The AppKit adapter receives only translated labels and a random notice index.
//! No application data are passed through distributed notifications.
use super::{Action, Capability, Status};
use async_channel::Sender;
use std::{
    ffi::{CString, c_char},
    sync::OnceLock,
};

pub const COMBO: &str = "Ctrl+Shift+Space";

#[link(name = "AppKit", kind = "framework")]
#[link(name = "Foundation", kind = "framework")]
#[link(name = "Carbon", kind = "framework")]
#[link(name = "UserNotifications", kind = "framework")]
unsafe extern "C" {
    fn stolz_start_error();
    fn stolz_prepare(post: extern "C" fn(u32, u32));
    fn stolz_claim(name: *const c_char) -> i32;
    fn stolz_apply(tray: bool, hotkey: bool, alert: bool, tooltip: *const c_char) -> u32;
    fn stolz_row(index: u32, title: *const c_char, selected: bool);
    fn stolz_permission();
    fn stolz_notice(index: u32, title: *const c_char) -> bool;
    fn stolz_finish();
}

static EVENTS: OnceLock<Sender<Action>> = OnceLock::new();
extern "C" fn event(kind: u32, value: u32) {
    let Some(tx) = EVENTS.get() else { return };
    let cmd = match kind {
        1 => Action::Open,
        2 => Action::Inbox,
        3 => Action::Toggle("notifications"),
        4 => Action::Toggle("shortcut"),
        5 => Action::Exit,
        6 => Action::Notice(value),
        7 => Action::PermissionDenied,
        8 => Action::Suspend,
        9 => Action::Resume,
        10 => Action::ShellReset,
        11 => Action::New(None),
        _ => return,
    };
    let _ = tx.try_send(cmd);
}

fn label(text: &str) -> CString {
    CString::new(text).unwrap_or_default()
}

pub fn start_error() {
    unsafe { stolz_start_error() }
}

pub fn prepare(tx: Sender<Action>) {
    let _ = EVENTS.set(tx);
    // Installed before AppKit finishes starting, even when the Dock opens us.
    unsafe { stolz_prepare(event) }
}

pub struct Native {
    last: Option<Status>,
    state: Capability,
}

impl Native {
    pub fn new(key: &str, _tx: Sender<Action>) -> Result<Option<Self>, ()> {
        let name = label(key);
        match unsafe { stolz_claim(name.as_ptr()) } {
            0 => Ok(None),
            1 => Ok(Some(Self {
                last: None,
                state: Capability::default(),
            })),
            _ => Err(()),
        }
    }

    pub fn reset(&mut self) {
        self.last = None
    }

    pub fn apply(&mut self, status: &Status) -> Capability {
        if self.last.as_ref() != Some(status) {
            let text = label(&status.tooltip);
            let accepted =
                unsafe { stolz_apply(status.tray, status.keys, status.alert, text.as_ptr()) };
            self.state = Capability {
                tray: accepted & 1 != 0,
                shortcut: accepted & 2 != 0,
            };
            if self.state.tray {
                for (title, action, checked) in status.menu(self.state.shortcut) {
                    let index = match action {
                        _ if title.is_empty() => 0,
                        Action::Open => 1,
                        Action::New(_) => 11,
                        Action::Inbox => 2,
                        Action::Toggle("notifications") => 3,
                        Action::Toggle("shortcut") => 4,
                        Action::Exit => 5,
                        _ => continue,
                    };
                    let title = label(&title);
                    unsafe { stolz_row(index, title.as_ptr(), checked) }
                }
            }
            self.last = Some(status.clone());
        }
        self.state
    }

    pub fn ask_permission(&self) {
        unsafe { stolz_permission() }
    }
    pub fn show(&mut self, id: u32, message: &str) -> bool {
        let text = label(message);
        unsafe { stolz_notice(id, text.as_ptr()) }
    }
    // AppKit itself displays the menu. Only Windows asks Rust for a popup.
    pub fn popup(&self) -> Option<Action> {
        None
    }
}

impl Drop for Native {
    fn drop(&mut self) {
        unsafe { stolz_finish() }
    }
}

#[cfg(feature = "lab")]
pub fn test_hotkey() {
    event(1, 0)
}
#[cfg(feature = "lab")]
pub fn test_notice() {
    event(2, 0)
}
