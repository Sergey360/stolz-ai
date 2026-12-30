//! Windows notification area. A user action can only show a window, switch
//! the indicator preferences, or exit this client. No arguments are executed.
use super::{Action, Capability, Status};
use async_channel::Sender;
use std::{
    cell::{Cell, RefCell},
    ffi::OsStr,
    os::windows::ffi::OsStrExt,
    ptr::{null, null_mut},
    thread::JoinHandle,
};
use windows_sys::Win32::{
    Foundation::*,
    Graphics::Gdi::*,
    System::{LibraryLoader::GetModuleHandleW, RemoteDesktop::*, Threading::*},
    UI::{Input::KeyboardAndMouse::*, Shell::*, WindowsAndMessaging::*},
};

/// Keep at most one empty native surface. Repeatedly creating graphics
/// devices/COM objects on the same thread accumulates handles on Windows.
pub fn visible(window: &gpui::Window, show: bool) -> bool {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    let Ok(handle) = HasWindowHandle::window_handle(window) else {
        return false;
    };
    let RawWindowHandle::Win32(win) = handle.as_raw() else {
        return false;
    };
    let hwnd = win.hwnd.get() as HWND;
    unsafe {
        if IsWindow(hwnd) == 0 {
            return false;
        }
        let op = if show {
            if IsIconic(hwnd) != 0 {
                SW_RESTORE
            } else {
                SW_SHOW
            }
        } else {
            SW_HIDE
        };
        ShowWindowAsync(hwnd, op) != 0
    }
}
fn fit_window(frame: RECT, area: RECT) -> Option<(i32, i32, i32, i32)> {
    let width = (frame.right - frame.left).min(area.right - area.left);
    let height = (frame.bottom - frame.top).min(area.bottom - area.top);
    if width <= 0 || height <= 0 {
        return None;
    }
    let left = frame.left.clamp(area.left, area.right - width);
    let top = frame.top.clamp(area.top, area.bottom - height);
    if left == frame.left
        && top == frame.top
        && left + width == frame.right
        && top + height == frame.bottom
    {
        return None;
    }
    Some((left, top, width, height))
}

/// The OS reports both rectangles in the same DPI context. Keep the existing
/// native window (including its editor) when a display stops being available.
pub fn recover_position(window: &gpui::Window) {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    let Ok(handle) = HasWindowHandle::window_handle(window) else {
        return;
    };
    let RawWindowHandle::Win32(win) = handle.as_raw() else {
        return;
    };
    let hwnd = win.hwnd.get() as HWND;
    unsafe {
        if IsIconic(hwnd) != 0 || IsZoomed(hwnd) != 0 || window.is_fullscreen() {
            return;
        }
        let mut frame = RECT::default();
        let monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if GetWindowRect(hwnd, &mut frame) == 0 || GetMonitorInfoW(monitor, &mut info) == 0 {
            return;
        }
        if let Some((x, y, width, height)) = fit_window(frame, info.rcWork) {
            SetWindowPos(
                hwnd,
                null_mut(),
                x,
                y,
                width,
                height,
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
            );
        }
    }
}

#[cfg(test)]
mod monitor_tests {
    use super::*;
    #[test]
    fn fit_after_screen_change() {
        let area = RECT {
            left: -1920,
            top: 0,
            right: 0,
            bottom: 1040,
        };
        let gone = RECT {
            left: 80,
            top: 40,
            right: 1260,
            bottom: 840,
        };
        assert_eq!(fit_window(gone, area), Some((-1180, 40, 1180, 800)));
        let scaled = RECT {
            left: -2560,
            top: -90,
            right: -200,
            bottom: 1600,
        };
        assert_eq!(fit_window(scaled, area), Some((-1920, 0, 1920, 1040)));
        let fits = RECT {
            left: -1240,
            top: 40,
            right: -50,
            bottom: 860,
        };
        assert_eq!(fit_window(fits, area), None);
    }
}

const FIRST: u32 = WM_APP + 100;
const LAST: u32 = 0xbfff;
const KEY: i32 = 0x5209;
const KIND: u32 = 0x5354;
pub const COMBO: &str = "Ctrl+Alt+Space";

#[cfg(feature = "lab")]
thread_local! {static TEST_HWND:Cell<HWND>=const{Cell::new(null_mut())};}
#[cfg(feature = "lab")]
pub fn test_event(active: bool) {
    let which = if active {
        WTS_REMOTE_CONNECT
    } else {
        WTS_REMOTE_DISCONNECT
    };
    TEST_HWND.with(|h| unsafe {
        PostMessageW(h.get(), WM_WTSSESSION_CHANGE, which as usize, 0);
    });
}
#[cfg(feature = "lab")]
pub fn test_display() {
    TEST_HWND.with(|h| unsafe {
        PostMessageW(h.get(), WM_DISPLAYCHANGE, 0, 0);
    });
}
#[cfg(feature = "lab")]
pub fn test_hotkey() {
    TEST_HWND.with(|h| unsafe {
        PostMessageW(h.get(), WM_HOTKEY, KEY as usize, 0);
    });
}
#[cfg(feature = "lab")]
pub fn test_notice() {
    LOCAL.with(|cell| {
        if let Some(route) = cell.borrow().as_ref() {
            let hwnd = TEST_HWND.with(Cell::get);
            unsafe {
                for event in [NIN_BALLOONSHOW, NIN_BALLOONUSERCLICK] {
                    PostMessageW(
                        hwnd,
                        route.current.get(),
                        0,
                        ((KIND << 16) | event) as isize,
                    );
                }
            }
        }
    })
}

struct Route {
    tx: Sender<Action>,
    created: u32,
    current: Cell<u32>,
    showing: Cell<bool>,
}
thread_local! { static LOCAL: RefCell<Option<Route>>=const{RefCell::new(None)}; }

pub fn start_error() {
    // Bootstrap may fail before the profile language is available.
    let message = if cfg!(feature = "portable") {
        wide(concat!(
            "Не удалось открыть окно. Проверьте путь командой stolz.exe profile. Если профилей несколько, укажите папку через --home. Распакуйте весь архив в новую папку. Для работы в браузере запустите Start-Web.cmd.\n\n",
            "Couldn’t open the window. Check the path with stolz.exe profile. Use --home to select one of several profiles. Extract the complete archive to a new folder. Run Start-Web.cmd to use the browser."
        ))
    } else {
        wide(concat!(
            "Не удалось открыть окно. При нескольких профилях укажите папку через --home. Проверьте установку Python и папку приложения. Для работы в браузере запустите Start.cmd из исходников.\n\n",
            "Couldn’t open the window. Use --home to select one of several profiles. Check Python and the application folder. Run Start.cmd from the source folder to use the browser."
        ))
    };
    let title = wide("Stolz AI");
    unsafe {
        MessageBoxW(
            null_mut(),
            message.as_ptr(),
            title.as_ptr(),
            MB_OK | MB_ICONERROR,
        );
    }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
fn fill(out: &mut [u16], s: &str) {
    let n = out.len() - 1;
    for (a, b) in out[..n].iter_mut().zip(s.encode_utf16()) {
        *a = b
    }
}

unsafe extern "system" fn callback(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    // Do not dereference message parameters or interpret a callback as a
    // command. Resolve the event only from our own last displayed notice.
    let consumed = LOCAL
        .try_with(|cell| {
            let Ok(route) = cell.try_borrow() else {
                return false;
            };
            let Some(info) = route.as_ref() else {
                return false;
            };
            let event = match msg {
                WM_HOTKEY if w == KEY as usize => Action::Open,
                WM_WTSSESSION_CHANGE => match w as u32 {
                    WTS_SESSION_LOCK | WTS_REMOTE_DISCONNECT | WTS_CONSOLE_DISCONNECT => {
                        Action::Suspend
                    }
                    WTS_SESSION_UNLOCK | WTS_REMOTE_CONNECT | WTS_CONSOLE_CONNECT => Action::Resume,
                    _ => return false,
                },
                WM_DISPLAYCHANGE => Action::DisplayChanged,
                n if n == info.created && n != 0 => Action::ShellReset,
                FIRST..=LAST if ((l as u32) >> 16) == KIND => {
                    let code = l as u32 & 0xffff;
                    match code {
                        WM_CONTEXTMENU => Action::Menu,
                        NIN_SELECT => Action::Open,
                        n if n == NIN_SELECT + 1 => Action::Open,
                        NIN_BALLOONSHOW if msg == info.current.get() => {
                            info.showing.set(true);
                            return true;
                        }
                        NIN_BALLOONHIDE | NIN_BALLOONTIMEOUT if msg == info.current.get() => {
                            info.showing.set(false);
                            return true;
                        }
                        NIN_BALLOONUSERCLICK
                            if msg == info.current.get() && info.showing.replace(false) =>
                        {
                            Action::Notice(msg - FIRST)
                        }
                        NIN_BALLOONUSERCLICK => Action::Inbox,
                        _ => return true,
                    }
                }
                _ => return false,
            };
            let _ = info.tx.try_send(event);
            true
        })
        .unwrap_or(false);
    if consumed {
        0
    } else {
        unsafe { DefWindowProcW(hwnd, msg, w, l) }
    }
}

struct Signal {
    reopen: HANDLE,
    stop: HANDLE,
    listener: Option<JoinHandle<()>>,
}
impl Signal {
    fn claim(key: &str, tx: Sender<Action>) -> Result<Option<Self>, ()> {
        let name = wide(&format!("Local\\StolzAI.Window.{key}"));
        // Session-local, named auto-reset event. A second launch sends a
        // signal with no payload and exits before constructing a view.
        unsafe {
            let reopen = CreateEventW(null(), 0, 0, name.as_ptr());
            if reopen.is_null() {
                return Err(());
            }
            if GetLastError() == ERROR_ALREADY_EXISTS {
                let ok = SetEvent(reopen) != 0;
                CloseHandle(reopen);
                return if ok { Ok(None) } else { Err(()) };
            }
            let stop = CreateEventW(null(), 1, 0, null());
            if stop.is_null() {
                CloseHandle(reopen);
                return Err(());
            }
            let events = [stop as usize, reopen as usize];
            let mut guard = Self {
                reopen,
                stop,
                listener: None,
            };
            guard.listener = Some(
                std::thread::Builder::new()
                    .name("stolz-reopen".into())
                    .spawn(move || {
                        let handles = events.map(|v| v as HANDLE);
                        while WaitForMultipleObjects(2, handles.as_ptr(), 0, INFINITE)
                            == WAIT_OBJECT_0 + 1
                        {
                            if tx.try_send(Action::Open).is_err() {
                                break;
                            }
                        }
                    })
                    .map_err(|_| ())?,
            );
            Ok(Some(guard))
        }
    }
}
impl Drop for Signal {
    fn drop(&mut self) {
        unsafe {
            SetEvent(self.stop);
        }
        if let Some(thread) = self.listener.take() {
            let _ = thread.join();
        }
        unsafe {
            CloseHandle(self.reopen);
            CloseHandle(self.stop);
        }
    }
}

fn app_icon() -> HICON {
    let path = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|dir| dir.join("stolz.ico")));
    let Some(path) = path else { return null_mut() };
    let raw: Vec<u16> = OsStr::new(&path).encode_wide().chain([0]).collect();
    unsafe {
        LoadImageW(
            null_mut(),
            raw.as_ptr(),
            IMAGE_ICON,
            32,
            32,
            LR_LOADFROMFILE,
        )
    }
}

// Render a small amber dot into a private, top-down BGRA icon, preserving
// the application mark. No display or user window is captured.
fn marked_icon(original: HICON) -> HICON {
    if original.is_null() {
        return null_mut();
    }
    unsafe {
        let dc = CreateCompatibleDC(null_mut());
        if dc.is_null() {
            return null_mut();
        }
        let mut bitmap = BITMAPINFO::default();
        bitmap.bmiHeader = BITMAPINFOHEADER {
            biSize: size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: 32,
            biHeight: -32,
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB,
            ..Default::default()
        };
        let mut bytes = null_mut();
        let image = CreateDIBSection(dc, &bitmap, DIB_RGB_COLORS, &mut bytes, null_mut(), 0);
        let empty = [0u8; 128];
        let mask = CreateBitmap(32, 32, 1, 1, empty.as_ptr().cast());
        let mut result = null_mut();
        if !image.is_null() && !mask.is_null() && !bytes.is_null() {
            let before = SelectObject(dc, image);
            std::ptr::write_bytes(bytes.cast::<u8>(), 0, 4096);
            let drawn = DrawIconEx(dc, 0, 0, original, 32, 32, 0, null_mut(), DI_NORMAL) != 0;
            GdiFlush();
            SelectObject(dc, before);
            if drawn {
                let pixels = std::slice::from_raw_parts_mut(bytes.cast::<u32>(), 1024);
                for y in 0i32..16 {
                    for x in 16i32..32 {
                        let distance = (x - 25).pow(2) + (y - 6).pow(2);
                        if distance <= 49 {
                            pixels[(y * 32 + x) as usize] = if distance <= 25 {
                                0xffffb54b
                            } else {
                                0xff15201e
                            }
                        }
                    }
                }
                result = CreateIconIndirect(&ICONINFO {
                    fIcon: 1,
                    hbmColor: image,
                    hbmMask: mask,
                    ..Default::default()
                });
            }
        }
        if !mask.is_null() {
            DeleteObject(mask);
        }
        if !image.is_null() {
            DeleteObject(image);
        }
        DeleteDC(dc);
        result
    }
}

pub struct Native {
    _claim: Signal,
    hwnd: HWND,
    icon: HICON,
    marked: HICON,
    registered: bool,
    hotkey: bool,
    added: bool,
    callback: u32,
    last: Option<Status>,
}

impl Native {
    pub fn new(key: &str, tx: Sender<Action>) -> Result<Option<Self>, ()> {
        let Some(owner) = Signal::claim(key, tx.clone())? else {
            return Ok(None);
        };
        let name = wide("StolzAI.TaskIndicator");
        unsafe {
            let module = GetModuleHandleW(null());
            let class = WNDCLASSW {
                lpfnWndProc: Some(callback),
                hInstance: module,
                lpszClassName: name.as_ptr(),
                ..Default::default()
            };
            if RegisterClassW(&class) == 0 && GetLastError() != ERROR_CLASS_ALREADY_EXISTS {
                return Err(());
            }
            let hwnd = CreateWindowExW(
                WS_EX_TOOLWINDOW,
                name.as_ptr(),
                name.as_ptr(),
                WS_POPUP,
                0,
                0,
                0,
                0,
                null_mut(),
                null_mut(),
                module,
                null(),
            );
            if hwnd.is_null() {
                return Err(());
            }
            #[cfg(feature = "lab")]
            TEST_HWND.with(|h| h.set(hwnd));
            let created = RegisterWindowMessageW(wide("TaskbarCreated").as_ptr());
            LOCAL.with(|cell| {
                *cell.borrow_mut() = Some(Route {
                    tx,
                    created,
                    current: Cell::new(FIRST),
                    showing: Cell::new(false),
                })
            });
            let registered = WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION) != 0;
            let icon = app_icon();
            let marked = marked_icon(icon);
            Ok(Some(Self {
                _claim: owner,
                icon,
                marked,
                hwnd,
                registered,
                hotkey: false,
                added: false,
                callback: FIRST,
                last: None,
            }))
        }
    }

    fn data(&self) -> NOTIFYICONDATAW {
        NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.hwnd,
            uID: KIND,
            uCallbackMessage: self.callback,
            ..Default::default()
        }
    }

    pub fn reset(&mut self) {
        self.erase();
        self.last = None;
    }

    pub fn apply(&mut self, s: &Status) -> Capability {
        if self.last.as_ref() != Some(s) {
            let changed = self.last.as_ref().is_none_or(|v| v.keys != s.keys);
            if changed {
                if self.hotkey {
                    unsafe {
                        UnregisterHotKey(self.hwnd, KEY);
                    }
                }
                self.hotkey = s.keys
                    && unsafe {
                        RegisterHotKey(
                            self.hwnd,
                            KEY,
                            MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                            VK_SPACE as u32,
                        ) != 0
                    };
            }
            if s.tray && !self.icon.is_null() {
                let mut n = self.data();
                n.uFlags = NIF_ICON | NIF_TIP | NIF_SHOWTIP | NIF_MESSAGE;
                n.hIcon = if s.alert && !self.marked.is_null() {
                    self.marked
                } else {
                    self.icon
                };
                fill(&mut n.szTip, &s.tooltip);
                unsafe {
                    if self.added && Shell_NotifyIconW(NIM_MODIFY, &n) == 0 {
                        self.erase()
                    }
                    if !self.added && Shell_NotifyIconW(NIM_ADD, &n) != 0 {
                        self.added = true;
                        n.Anonymous.uVersion = NOTIFYICON_VERSION_4;
                        if Shell_NotifyIconW(NIM_SETVERSION, &n) == 0 {
                            self.erase()
                        }
                    }
                }
            } else {
                self.erase()
            }
            self.last = Some(s.clone());
        }
        Capability {
            tray: self.added,
            shortcut: self.hotkey,
        }
    }

    fn erase(&mut self) {
        if self.added {
            unsafe {
                Shell_NotifyIconW(NIM_DELETE, &self.data());
            }
            self.added = false;
        }
    }

    pub fn popup(&self) -> Option<Action> {
        let s = self.last.as_ref()?;
        let rows = s.menu(self.hotkey);
        unsafe {
            let menu = CreatePopupMenu();
            if menu.is_null() {
                return None;
            }
            for (i, (label, _, checked)) in rows.iter().enumerate() {
                if label.is_empty() {
                    AppendMenuW(menu, MF_SEPARATOR, 0, null());
                    continue;
                }
                let name = wide(label);
                AppendMenuW(
                    menu,
                    MF_STRING | if *checked { MF_CHECKED } else { 0 },
                    i + 1,
                    name.as_ptr(),
                );
            }
            let mut pt = POINT::default();
            GetCursorPos(&mut pt);
            SetForegroundWindow(self.hwnd);
            let command = TrackPopupMenu(
                menu,
                TPM_RETURNCMD | TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                self.hwnd,
                null(),
            );
            PostMessageW(self.hwnd, WM_NULL, 0, 0);
            DestroyMenu(menu);
            Shell_NotifyIconW(NIM_SETFOCUS, &self.data());
            if command <= 0 {
                return None;
            }
            rows.get(command as usize - 1).map(|row| row.1.clone())
        }
    }

    pub fn show(&mut self, id: u32, message: &str) -> bool {
        if !self.added || id > LAST - FIRST {
            return false;
        }
        self.callback = FIRST + id;
        LOCAL.with(|cell| {
            if let Some(route) = cell.borrow().as_ref() {
                route.current.set(self.callback);
                route.showing.set(false);
            }
        });
        let mut n = self.data();
        n.uFlags = NIF_INFO | NIF_MESSAGE | NIF_REALTIME;
        n.dwInfoFlags = NIIF_INFO | NIIF_RESPECT_QUIET_TIME | NIIF_NOSOUND;
        fill(&mut n.szInfoTitle, "Stolz AI");
        fill(&mut n.szInfo, message);
        unsafe { Shell_NotifyIconW(NIM_MODIFY, &n) != 0 }
    }

    pub fn ask_permission(&self) {}
}

impl Drop for Native {
    fn drop(&mut self) {
        self.erase();
        LOCAL.with(|cell| cell.borrow_mut().take());
        unsafe {
            if self.hotkey {
                UnregisterHotKey(self.hwnd, KEY);
            }
            if self.registered {
                WTSUnRegisterSessionNotification(self.hwnd);
            }
            DestroyWindow(self.hwnd);
            for icon in [self.icon, self.marked] {
                if !icon.is_null() {
                    DestroyIcon(icon);
                }
            }
        }
    }
}
