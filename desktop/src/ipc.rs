//! The renderer only holds the two ends of the child process pipes.
use async_channel::{Receiver, Sender};
use serde_json::Value;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::Duration;

#[derive(Default, Clone)]
pub struct Options {
    pub home: Option<PathBuf>,
    pub existing: bool,
    pub indicator: bool,
    pub profile: String,
    pub smoke: bool,
    #[cfg(feature = "lab")]
    pub lab: Option<PathBuf>,
    #[cfg(feature = "lab")]
    pub scenario: String,
}

impl Options {
    pub fn from_args() -> Option<Self> {
        let mut args = std::env::args_os().skip(1);
        let mut opts = Self::default();
        while let Some(arg) = args.next() {
            if arg == "--home" && opts.home.is_none() {
                let home = PathBuf::from(args.next()?);
                if !home.is_absolute() {
                    return None;
                }
                opts.home = Some(home);
            } else if arg == "--smoke" {
                opts.existing = true;
                opts.smoke = true;
            } else if arg == "--existing" {
                opts.existing = true;
            } else {
                #[cfg(feature = "lab")]
                if arg == "--lab" {
                    let dir = PathBuf::from(args.next()?);
                    if !dir.is_absolute() || !dir.is_dir() {
                        return None;
                    }
                    opts.lab = Some(dir);
                    opts.smoke = true;
                    opts.existing = true;
                    continue;
                }
                #[cfg(feature = "lab")]
                if arg == "--scenario" && opts.lab.is_some() && opts.scenario.is_empty() {
                    let scenario = args.next()?.into_string().ok()?;
                    if !matches!(
                        scenario.as_str(),
                        "layout"
                            | "stream"
                            | "stress"
                            | "idle"
                            | "shell"
                            | "cycles"
                            | "windows"
                            | "background"
                            | "quiet"
                            | "removal"
                            | "graphics"
                            | "graphics-short"
                    ) {
                        return None;
                    }
                    opts.scenario = scenario;
                    continue;
                }
                return None;
            }
        }
        if opts.smoke && opts.home.is_none() {
            return None;
        }
        Some(opts)
    }
}

struct Link {
    helper: Child,
    writer: Option<ChildStdin>,
    reader: BufReader<ChildStdout>,
}

impl Drop for Link {
    fn drop(&mut self) {
        self.writer.take();
        // Reap the helper after EOF. The controller does not use this pipe.
        for _ in 0..15 {
            if self.helper.try_wait().ok().flatten().is_some() {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.helper.kill();
        let _ = self.helper.wait();
    }
}

impl Link {
    fn open(options: &Options) -> Option<Self> {
        let exe = std::env::current_exe().ok()?;
        let root = exe.parent()?;
        let resources = if cfg!(target_os = "macos") {
            root.parent()?.join("Resources")
        } else {
            root.to_owned()
        };
        let python = std::fs::read_to_string(resources.join("python.txt")).ok()?;
        if !Path::new(&python).is_absolute() || !Path::new(&python).is_file() {
            return None;
        }
        let mut cmd = Command::new(python);
        cmd.args(["-I", "-B", "-X", "utf8"])
            .arg(resources.join("Stolz.pyz"))
            .arg("--window-io")
            .current_dir(&resources)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        if let Some(home) = &options.home {
            cmd.arg("--home").arg(home);
        }
        if options.indicator {
            cmd.arg("--indicator");
        }
        if options.existing {
            cmd.arg("--existing");
        }
        #[cfg(feature = "lab")]
        if options.lab.is_some() {
            cmd.arg("--fixture");
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000);
        }
        let mut helper = cmd.spawn().ok()?;
        let writer = helper.stdin.take();
        let reader = BufReader::new(helper.stdout.take()?);
        Some(Self {
            helper,
            writer,
            reader,
        })
    }

    fn call(&mut self, data: &Value) -> Option<Value> {
        let mut bytes = serde_json::to_vec(data).ok()?;
        if bytes.len() > 511_999 {
            return None;
        }
        bytes.push(b'\n');
        let stdin = self.writer.as_mut()?;
        stdin.write_all(&bytes).ok()?;
        stdin.flush().ok()?;
        let mut reply = Vec::new();
        (&mut self.reader)
            .take(8 * 1024 * 1024 + 1)
            .read_until(b'\n', &mut reply)
            .ok()?;
        if reply.last() != Some(&b'\n') {
            return None;
        }
        serde_json::from_slice(&reply).ok()
    }
}

/// A single serialized transport for all workspaces. The indicator deliberately
/// remains on its own restricted channel, even while all editors are closed.
struct Envelope {
    address: [u64; 3],
    message: Value,
    reply: Option<Sender<Value>>,
}

#[derive(Clone)]
pub struct Hub {
    tx: Sender<Envelope>,
}

impl Hub {
    pub fn new(mut options: Options) -> Self {
        options.existing = true;
        let (tx, queue) = async_channel::unbounded::<Envelope>();
        std::thread::spawn(move || {
            use std::collections::HashSet;
            let mut active = HashSet::new();
            let mut pipe: Option<Link> = None;
            while let Ok(Envelope {
                address,
                mut message,
                reply,
            }) = queue.recv_blocking()
            {
                let key = (address[0], address[1]);
                if reply.is_none() {
                    if !active.remove(&key) {
                        continue;
                    }
                    if active.is_empty() {
                        pipe = None;
                        continue;
                    }
                } else if address[2] == 1 && message["op"] == "sync" {
                    if pipe.is_none() {
                        pipe = Link::open(&options);
                    }
                    active.insert(key);
                } else if !active.contains(&key) {
                    if let Some(tx) = reply {
                        tx.close();
                    }
                    continue;
                }
                message["channel"] = serde_json::json!(address);
                let received = pipe.as_mut().and_then(|p| p.call(&message));
                if let Some(data) = received.filter(|v| v["channel"] == message["channel"]) {
                    if let Some(tx) = reply {
                        let _ = tx.try_send(data);
                    }
                } else {
                    // Unknown mutation outcome. Invalidate all lanes without replay.
                    pipe = None;
                    active.clear();
                    if let Some(tx) = reply {
                        tx.close();
                    }
                }
            }
        });
        Self { tx }
    }

    pub fn window(&self, id: u64, generation: u64) -> Worker {
        let (sender, replies) = async_channel::bounded(2);
        Worker {
            requests: Requests::Shared(Lane {
                hub: self.clone(),
                id,
                generation,
                sequence: std::cell::Cell::new(0),
                sender,
            }),
            replies,
        }
    }
}

struct Lane {
    hub: Hub,
    id: u64,
    generation: u64,
    sequence: std::cell::Cell<u64>,
    sender: Sender<Value>,
}

impl Lane {
    fn send(&self, message: Value, reply: Option<Sender<Value>>) -> bool {
        let Some(serial) = self.sequence.get().checked_add(1) else {
            return false;
        };
        let request = Envelope {
            address: [self.id, self.generation, serial],
            message,
            reply,
        };
        if self.hub.tx.try_send(request).is_err() {
            return false;
        }
        self.sequence.set(serial);
        true
    }
}

impl Drop for Lane {
    fn drop(&mut self) {
        if self.sequence.get() > 0 {
            self.send(serde_json::json!({"op":"close-window"}), None);
        }
    }
}

enum Requests {
    Direct(Sender<Value>),
    Shared(Lane),
}

pub struct Worker {
    requests: Requests,
    pub replies: Receiver<Value>,
}

impl Worker {
    pub fn new(options: Options) -> Self {
        let (requests, queue) = async_channel::bounded::<Value>(2);
        let (sender, replies) = async_channel::bounded(2);
        std::thread::spawn(move || {
            let Some(mut link) = Link::open(&options) else {
                return;
            };
            while let Ok(message) = queue.recv_blocking() {
                let Some(reply) = link.call(&message) else {
                    break;
                };
                if sender.send_blocking(reply).is_err() {
                    break;
                }
            }
        });
        Self {
            requests: Requests::Direct(requests),
            replies,
        }
    }

    pub fn shared(&self) -> bool {
        matches!(self.requests, Requests::Shared(_))
    }

    pub fn renewed(&self, opts: Options) -> Self {
        match &self.requests {
            Requests::Direct(_) => Self::new(opts),
            Requests::Shared(lane) => lane.hub.window(lane.id, lane.generation + 1),
        }
    }

    pub fn request(&self, data: Value) -> bool {
        match &self.requests {
            Requests::Direct(tx) => tx.try_send(data).is_ok(),
            Requests::Shared(lane) => lane.send(data, Some(lane.sender.clone())),
        }
    }
}
