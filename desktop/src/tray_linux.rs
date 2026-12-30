//! No system tray dependency. A second launch activates the same profile.
//! This socket transfers no data and grants no access to the local service.
use super::{Action, Capability, Status};
use async_channel::Sender;
use std::io::ErrorKind;
use std::os::linux::net::SocketAddrExt;
use std::os::unix::net::{SocketAddr, UnixListener, UnixStream};
use std::os::fd::AsRawFd;

pub fn start_error() {
    eprintln!("Stolz AI: cannot start the window. Check the profile, display and graphics drivers. Use --home to select one of several profiles. \
               On X11 without a GPU, install EGL and Mesa OpenGL. Use --web to open in a browser.");
}

fn same_user(stream: &UnixStream) -> bool {
    let mut credentials = std::mem::MaybeUninit::<libc::ucred>::uninit();
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    // SAFETY: stream owns a live fd. Only read an initialized SO_PEERCRED result.
    unsafe {
        libc::getsockopt(stream.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED,
            credentials.as_mut_ptr().cast(), &mut length) == 0
            && length as usize == std::mem::size_of::<libc::ucred>()
            && credentials.assume_init().uid == libc::geteuid()
    }
}

pub struct Native;

impl Native {
    pub fn new(key: &str, tx: Sender<Action>) -> Result<Option<Self>, ()> {
        let address = SocketAddr::from_abstract_name(format!("stolz.window.{key}")).map_err(|_| ())?;
        let owner = match UnixListener::bind_addr(&address) {
            Ok(listener) => listener,
            Err(err) if err.kind() == ErrorKind::AddrInUse => {
                let stream = UnixStream::connect_addr(&address).map_err(|_| ())?;
                return if same_user(&stream) { Ok(None) } else { Err(()) };
            }
            Err(_) => return Err(()),
        };
        std::thread::Builder::new().name("stolz-activate".into()).spawn(move || {
            for incoming in owner.incoming() {
                let Ok(stream) = incoming else { break };
                if same_user(&stream) && tx.try_send(Action::Open).is_err() && tx.is_closed() {
                    break;
                }
            }
        }).map_err(|_| ())?;
        Ok(Some(Self))
    }

    pub fn reset(&mut self) {}
    pub fn apply(&mut self, _: &Status) -> Capability { Capability::default() }
    pub fn ask_permission(&self) {}
    pub fn show(&mut self, _: u32, _: &str) -> bool { false }
    pub fn popup(&self) -> Option<Action> { None }
}
