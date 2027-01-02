//! U-Boot file-backed EFI variables (`ubootefi.var`, #1296).
//!
//! U-Boot on Apple Silicon has no `SetVariableRT`: `efivarfs` is read-only and
//! `efibootmgr` writes fail with `EROFS`. U-Boot keeps its variables in
//! `ubootefi.var` on the ESP instead. This module is the pure half of editing
//! that file: parse, edit and serialize, with no I/O beyond the two small
//! detection helpers at the end.
//!
//! File layout (little endian), after U-Boot's `efi_var_file.h`:
//! a 24-byte header (`u64` reserved, `u64` magic, `u32` total length,
//! `u32` CRC-32 of the entries), then entries. Each entry is `u32` data
//! length, `u32` attributes, `u64` time, 16-byte GUID, the NUL-terminated
//! UTF-16 name and the data, padded to 8 bytes.

use std::path::{Path, PathBuf};

use anyhow::{Result, bail};

/// `EFI_VAR_FILE_MAGIC` of U-Boot.
pub const MAGIC: u64 = 0x0161_5669_6645_6255;
const HEADER_LEN: usize = 24;
const ENTRY_HEADER_LEN: usize = 32;
/// The file's name on the ESP.
pub const FILE_NAME: &str = "ubootefi.var";

/// `EFI_GLOBAL_VARIABLE`, 8BE4DF61-93CA-11D2-AA0D-00E098032B8C, as stored.
pub const GLOBAL_GUID: [u8; 16] = [
    0x61, 0xdf, 0xe4, 0x8b, 0xca, 0x93, 0xd2, 0x11, 0xaa, 0x0d, 0x00, 0xe0, 0x98, 0x03, 0x2b, 0x8c,
];
/// NON_VOLATILE | BOOTSERVICE_ACCESS | RUNTIME_ACCESS.
pub const ATTR_BOOT: u32 = 0x7;

/// CRC-32 (IEEE 802.3, reflected, as U-Boot's `crc32`).
pub fn crc32(data: &[u8]) -> u32 {
    let mut crc = !0u32;
    for &b in data {
        crc ^= u32::from(b);
        for _ in 0..8 {
            crc = if crc & 1 != 0 {
                (crc >> 1) ^ 0xedb8_8320
            } else {
                crc >> 1
            };
        }
    }
    !crc
}

/// One variable.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Var {
    pub attr: u32,
    pub time: u64,
    pub guid: [u8; 16],
    pub name: String,
    pub data: Vec<u8>,
}

/// A parsed `ubootefi.var`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VarFile {
    reserved: u64,
    pub vars: Vec<Var>,
}

fn u32_at(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap())
}

fn u64_at(b: &[u8], at: usize) -> u64 {
    u64::from_le_bytes(b[at..at + 8].try_into().unwrap())
}

impl VarFile {
    /// An empty file.
    pub fn new() -> Self {
        Self {
            reserved: 0,
            vars: Vec::new(),
        }
    }

    /// Parse, verifying magic, length and CRC.
    pub fn parse(bytes: &[u8]) -> Result<Self> {
        if bytes.len() < HEADER_LEN {
            bail!("{FILE_NAME}: shorter than its header");
        }
        if u64_at(bytes, 8) != MAGIC {
            bail!("{FILE_NAME}: bad magic");
        }
        let total = u32_at(bytes, 16) as usize;
        if total < HEADER_LEN || total > bytes.len() {
            bail!("{FILE_NAME}: length {total} does not fit the file");
        }
        let body = &bytes[HEADER_LEN..total];
        if crc32(body) != u32_at(bytes, 20) {
            bail!("{FILE_NAME}: CRC mismatch");
        }
        let mut vars = Vec::new();
        let mut at = 0;
        while at < body.len() {
            let rest = &body[at..];
            if rest.len() < ENTRY_HEADER_LEN {
                bail!("{FILE_NAME}: truncated entry");
            }
            let data_len = u32_at(rest, 0) as usize;
            let mut units = Vec::new();
            let mut p = ENTRY_HEADER_LEN;
            loop {
                if p + 2 > rest.len() {
                    bail!("{FILE_NAME}: unterminated name");
                }
                let u = u16::from_le_bytes([rest[p], rest[p + 1]]);
                p += 2;
                if u == 0 {
                    break;
                }
                units.push(u);
            }
            let Some(end) = p.checked_add(data_len).filter(|e| *e <= rest.len()) else {
                bail!("{FILE_NAME}: entry data overruns the file");
            };
            vars.push(Var {
                attr: u32_at(rest, 4),
                time: u64_at(rest, 8),
                guid: rest[16..32].try_into().unwrap(),
                name: String::from_utf16(&units)?,
                data: rest[p..end].to_vec(),
            });
            at += end.next_multiple_of(8).min(rest.len());
        }
        Ok(Self {
            reserved: u64_at(bytes, 0),
            vars,
        })
    }

    /// Serialize with a fresh length and CRC.
    pub fn serialize(&self) -> Vec<u8> {
        let mut body = Vec::new();
        for v in &self.vars {
            let start = body.len();
            body.extend_from_slice(&(v.data.len() as u32).to_le_bytes());
            body.extend_from_slice(&v.attr.to_le_bytes());
            body.extend_from_slice(&v.time.to_le_bytes());
            body.extend_from_slice(&v.guid);
            for u in v.name.encode_utf16().chain([0]) {
                body.extend_from_slice(&u.to_le_bytes());
            }
            body.extend_from_slice(&v.data);
            body.resize(start + (body.len() - start).next_multiple_of(8), 0);
        }
        let mut out = Vec::with_capacity(HEADER_LEN + body.len());
        out.extend_from_slice(&self.reserved.to_le_bytes());
        out.extend_from_slice(&MAGIC.to_le_bytes());
        out.extend_from_slice(&((HEADER_LEN + body.len()) as u32).to_le_bytes());
        out.extend_from_slice(&crc32(&body).to_le_bytes());
        out.extend_from_slice(&body);
        out
    }

    pub fn get(&self, guid: &[u8; 16], name: &str) -> Option<&Var> {
        self.vars.iter().find(|v| &v.guid == guid && v.name == name)
    }

    /// Replace the data of a variable, or append it. Other variables keep
    /// their bytes and order.
    pub fn set(&mut self, guid: [u8; 16], name: &str, attr: u32, data: Vec<u8>) {
        if let Some(v) = self
            .vars
            .iter_mut()
            .find(|v| v.guid == guid && v.name == name)
        {
            v.data = data;
        } else {
            self.vars.push(Var {
                attr,
                time: 0,
                guid,
                name: name.to_string(),
                data,
            });
        }
    }

    /// `BootOrder` as boot numbers.
    pub fn boot_order(&self) -> Vec<u16> {
        self.get(&GLOBAL_GUID, "BootOrder")
            .map(|v| {
                v.data
                    .as_chunks::<2>()
                    .0
                    .iter()
                    .map(|c| u16::from_le_bytes(*c))
                    .collect()
            })
            .unwrap_or_default()
    }

    pub fn set_boot_order(&mut self, order: &[u16]) {
        let data = order.iter().flat_map(|n| n.to_le_bytes()).collect();
        self.set(GLOBAL_GUID, "BootOrder", ATTR_BOOT, data);
    }

    /// Put `num` first in `BootOrder`, without duplicating it.
    pub fn put_boot_first(&mut self, num: u16) {
        let mut order = self.boot_order();
        order.retain(|n| *n != num);
        order.insert(0, num);
        self.set_boot_order(&order);
    }

    /// Create or replace `Boot####` with a loader on `hd_node` (the raw
    /// hard-drive device-path node of the ESP) and `loader` (`\EFI\...`).
    pub fn set_boot_entry(&mut self, num: u16, description: &str, hd_node: &[u8], loader: &str) {
        let list = device_path(hd_node, loader);
        let mut data = 1u32.to_le_bytes().to_vec(); // LOAD_OPTION_ACTIVE
        data.extend_from_slice(&(list.len() as u16).to_le_bytes());
        for u in description.encode_utf16().chain([0]) {
            data.extend_from_slice(&u.to_le_bytes());
        }
        data.extend_from_slice(&list);
        self.set(GLOBAL_GUID, &boot_var_name(num), ATTR_BOOT, data);
    }

    /// Point the existing `Boot####` at another loader, keeping its
    /// hard-drive node and description.
    pub fn replace_loader(&mut self, num: u16, loader: &str) -> Result<()> {
        let name = boot_var_name(num);
        let Some(v) = self
            .vars
            .iter_mut()
            .find(|v| v.guid == GLOBAL_GUID && v.name == name)
        else {
            bail!("{name} does not exist");
        };
        v.data = replace_loader_path(&v.data, loader)?;
        Ok(())
    }

    /// The loader path of `Boot####`, as `\EFI\...`.
    pub fn loader_of(&self, num: u16) -> Option<String> {
        let v = self.get(&GLOBAL_GUID, &boot_var_name(num))?;
        let (_, list_at, list_len) = load_option_layout(&v.data).ok()?;
        let (start, end) = file_path_node(&v.data[list_at..list_at + list_len])?;
        let units: Vec<u16> = v.data[list_at + start + 4..list_at + end]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|c| u16::from_le_bytes(*c))
            .take_while(|u| *u != 0)
            .collect();
        String::from_utf16(&units).ok()
    }
}

impl Default for VarFile {
    fn default() -> Self {
        Self::new()
    }
}

/// `Boot0001` for 1.
pub fn boot_var_name(num: u16) -> String {
    format!("Boot{num:04X}")
}

fn file_node(loader: &str) -> Vec<u8> {
    let mut path: Vec<u8> = loader
        .encode_utf16()
        .chain([0])
        .flat_map(u16::to_le_bytes)
        .collect();
    let mut node = vec![0x04, 0x04];
    node.extend_from_slice(&((path.len() + 4) as u16).to_le_bytes());
    node.append(&mut path);
    node
}

const END_NODE: [u8; 4] = [0x7f, 0xff, 0x04, 0x00];

fn device_path(hd_node: &[u8], loader: &str) -> Vec<u8> {
    let mut list = hd_node.to_vec();
    list.extend_from_slice(&file_node(loader));
    list.extend_from_slice(&END_NODE);
    list
}

/// `(4, list_at, list_len)`: where the device-path list length is stored, and
/// where the list starts and how long it is.
fn load_option_layout(data: &[u8]) -> Result<(usize, usize, usize)> {
    if data.len() < 6 {
        bail!("load option too short");
    }
    let list_len = u16::from_le_bytes([data[4], data[5]]) as usize;
    let mut p = 6;
    loop {
        if p + 2 > data.len() {
            bail!("load option description is unterminated");
        }
        let u = u16::from_le_bytes([data[p], data[p + 1]]);
        p += 2;
        if u == 0 {
            break;
        }
    }
    if p + list_len > data.len() {
        bail!("load option device path overruns the data");
    }
    Ok((4, p, list_len))
}

/// Byte range of the first media file-path node in a device-path list.
fn file_path_node(list: &[u8]) -> Option<(usize, usize)> {
    let mut at = 0;
    while at + 4 <= list.len() {
        let len = u16::from_le_bytes([list[at + 2], list[at + 3]]) as usize;
        if len < 4 || at + len > list.len() {
            return None;
        }
        match (list[at], list[at + 1]) {
            (0x04, 0x04) => return Some((at, at + len)),
            (0x7f, 0xff) => return None,
            _ => {}
        }
        at += len;
    }
    None
}

/// Replace the file-path node of a load option's device path, keeping the
/// description, the other nodes and any trailing optional data.
pub fn replace_loader_path(data: &[u8], loader: &str) -> Result<Vec<u8>> {
    let (_, list_at, list_len) = load_option_layout(data)?;
    let list = &data[list_at..list_at + list_len];
    let Some((start, end)) = file_path_node(list) else {
        bail!("load option has no file-path node");
    };
    let mut new_list = list[..start].to_vec();
    new_list.extend_from_slice(&file_node(loader));
    new_list.extend_from_slice(&list[end..]);
    let mut out = data[..list_at].to_vec();
    out[4..6].copy_from_slice(&(new_list.len() as u16).to_le_bytes());
    out.extend_from_slice(&new_list);
    out.extend_from_slice(&data[list_at + list_len..]);
    Ok(out)
}

/// Whether `efivarfs` is mounted read-only, from `/proc/mounts` text.
pub fn efivarfs_read_only(proc_mounts: &str) -> bool {
    proc_mounts
        .lines()
        .filter_map(|l| {
            let mut f = l.split_whitespace();
            let (_, _, fstype, opts) = (f.next()?, f.next()?, f.next()?, f.next()?);
            (fstype == "efivarfs").then_some(opts)
        })
        .any(|opts| opts.split(',').any(|o| o == "ro"))
}

/// `ubootefi.var` under the ESP mount, when present.
pub fn var_file_path(esp: &Path) -> Option<PathBuf> {
    let p = esp.join(FILE_NAME);
    p.is_file().then_some(p)
}

/// File-backed editing applies when efivarfs is read-only and the ESP has the
/// file: `efibootmgr` writes cannot work there.
pub fn use_file_backend(proc_mounts: &str, esp: &Path) -> bool {
    efivarfs_read_only(proc_mounts) && var_file_path(esp).is_some()
}

#[cfg(test)]
mod tests {
    use super::*;

    // Drive node: type 4 sub 1, length 42, partition 1, GPT.
    fn hd() -> Vec<u8> {
        let mut n = vec![0x04, 0x01, 42, 0];
        n.extend_from_slice(&1u32.to_le_bytes());
        n.extend_from_slice(&2048u64.to_le_bytes());
        n.extend_from_slice(&4096u64.to_le_bytes());
        n.extend_from_slice(&[0xaa; 16]);
        n.extend_from_slice(&[0x02, 0x02]);
        n
    }

    fn sample() -> VarFile {
        let mut f = VarFile::new();
        f.set([7; 16], "Other", 3, vec![1, 2, 3]);
        f.set_boot_entry(1, "Fedora", &hd(), "\\EFI\\fedora\\shimaa64.efi");
        f.set_boot_order(&[1, 0]);
        f
    }

    #[test]
    fn crc32_check_value() {
        assert_eq!(crc32(b"123456789"), 0xcbf4_3926);
        assert_eq!(crc32(b""), 0);
    }

    #[test]
    fn round_trip_is_byte_exact_and_aligned() {
        let bytes = sample().serialize();
        assert_eq!(&bytes[8..16], &MAGIC.to_le_bytes());
        assert_eq!(u32_at(&bytes, 16) as usize, bytes.len());
        assert_eq!((bytes.len() - HEADER_LEN) % 8, 0);
        assert_eq!(VarFile::parse(&bytes).unwrap().serialize(), bytes);
        assert_eq!(VarFile::parse(&bytes).unwrap(), sample());
    }

    #[test]
    fn parse_rejects_corruption() {
        let good = sample().serialize();
        let mut bad_crc = good.clone();
        *bad_crc.last_mut().unwrap() ^= 1;
        let mut bad_magic = good.clone();
        bad_magic[8] ^= 1;
        for bad in [bad_crc, bad_magic, good[..10].to_vec(), good[..40].to_vec()] {
            assert!(VarFile::parse(&bad).is_err());
        }
    }

    #[test]
    fn boot_order_update_keeps_unrelated_bytes() {
        let mut f = sample();
        let before = f.get(&[7; 16], "Other").cloned();
        f.put_boot_first(5);
        assert_eq!(f.boot_order(), vec![5, 1, 0]);
        f.put_boot_first(0);
        assert_eq!(f.boot_order(), vec![0, 5, 1]);
        assert_eq!(f.get(&[7; 16], "Other").cloned(), before);
        assert_eq!(f.vars.len(), 3);
    }

    #[test]
    fn loader_replacement_keeps_drive_node_and_description() {
        let mut f = sample();
        assert_eq!(
            f.loader_of(1).as_deref(),
            Some("\\EFI\\fedora\\shimaa64.efi")
        );
        f.replace_loader(1, "\\EFI\\systemd\\systemd-bootaa64.efi")
            .unwrap();
        assert_eq!(
            f.loader_of(1).as_deref(),
            Some("\\EFI\\systemd\\systemd-bootaa64.efi")
        );
        let data = &f.get(&GLOBAL_GUID, "Boot0001").unwrap().data;
        let (_, at, len) = load_option_layout(data).unwrap();
        assert_eq!(at + len, data.len());
        assert_eq!(&data[at..at + hd().len()], hd().as_slice());
        assert!(f.replace_loader(9, "\\x").is_err());
        let reparsed = VarFile::parse(&f.serialize()).unwrap();
        assert_eq!(reparsed, f);
    }

    #[test]
    fn detection() {
        let ro = "efivarfs /sys/firmware/efi/efivars efivarfs ro,nosuid 0 0\n";
        let rw = "efivarfs /sys/firmware/efi/efivars efivarfs rw,nosuid 0 0\n";
        assert!(efivarfs_read_only(ro));
        assert!(!efivarfs_read_only(rw));
        assert!(!efivarfs_read_only("proc /proc proc ro 0 0\n"));
        let dir = tempfile::tempdir().unwrap();
        assert!(!use_file_backend(ro, dir.path()));
        std::fs::write(dir.path().join(FILE_NAME), sample().serialize()).unwrap();
        assert!(use_file_backend(ro, dir.path()));
        assert!(!use_file_backend(rw, dir.path()));
    }
}
