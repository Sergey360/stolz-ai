//! Fixed package layout, shared by the GUI and the small console launcher.
use std::path::{Path, PathBuf};
use std::process::Command;

fn packaged_file(base: &Path, relative: &str) -> Option<PathBuf> {
    let path = base.join(relative);
    let absolute = path.canonicalize().ok()?;
    if !absolute.starts_with(base.canonicalize().ok()?) || !absolute.is_file() {
        return None;
    }
    Some(path)
}

fn interpreter(resources: &Path) -> Option<PathBuf> {
    if !cfg!(feature = "portable") {
        let local = PathBuf::from(std::fs::read_to_string(resources.join("python.txt")).ok()?);
        return (local.is_absolute() && local.is_file()).then_some(local);
    }
    let marker = packaged_file(resources, "Stolz.build")?;
    let version = include_str!("../../workbench/__init__.py")
        .lines().find_map(|s| s.strip_prefix("VERSION = \""))?.strip_suffix('"')?;
    let target = match (std::env::consts::OS, std::env::consts::ARCH) {
        ("windows", "x86_64") => "windows-x64",
        ("macos", "aarch64") => "macos-arm64",
        ("macos", "x86_64") => "macos-x64",
        ("linux", "x86_64") => "linux-x64",
        _ => return None,
    };
    if std::fs::read_to_string(marker).ok()?.trim() != format!("{version} {target}") {
        return None;
    }
    let name = if cfg!(windows) { "runtime/python.exe" } else { "runtime/bin/python3.13" };
    packaged_file(resources, name)
}

pub fn command() -> Option<(Command, PathBuf)> {
    let exe = std::env::current_exe().ok()?;
    let root = exe.parent()?;
    let resources = if cfg!(target_os = "macos") {
        root.parent()?.join("Resources")
    } else {
        root.to_owned()
    };
    let mut cmd = Command::new(interpreter(&resources)?);
    cmd.args(["-I", "-B", "-X", "utf8"]).arg(packaged_file(&resources, "Stolz.pyz")?);
    #[cfg(target_os = "macos")]
    {
        // Apps launched via Finder do not inherit an interactive shell's PATH.
        let mut paths: Vec<_> = std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default())
            .filter(|p| p.is_absolute()).collect();
        for path in ["/usr/bin", "/bin", "/opt/homebrew/bin", "/usr/local/bin"] {
            paths.push(PathBuf::from(path));
        }
        if let Some(home) = std::env::var_os("HOME").map(PathBuf::from).filter(|p| p.is_absolute()) {
            paths.push(home.join(".local/bin"));
        }
        cmd.env("PATH", std::env::join_paths(paths).ok()?);
    }
    Some((cmd, resources))
}

pub fn launch(skip: usize) -> ! {
    if let Some((mut cmd, _)) = command() {
        cmd.args(std::env::args_os().skip(skip));
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            let _ = cmd.exec();
        }
        #[cfg(windows)]
        {
            if skip > 1 {
                use std::os::windows::process::CommandExt;
                cmd.creation_flags(0x0800_0000);
            }
            if let Ok(status) = cmd.status() {
                std::process::exit(status.code().unwrap_or(1));
            }
        }
    }
    eprintln!("Stolz AI: missing or incompatible application files. Extract the complete package again.");
    std::process::exit(1)
}
