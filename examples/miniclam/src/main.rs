//! A small signature scanner in the style of clamscan.
//!
//! miniclam [-r] [-i] <file or folder>...
//!   -r  look inside folders within folders
//!   -i  print only infected files
//! Ends with code 0 if nothing was found, 1 if something was, 2 if a file could not be read.
//!
//! It searches raw file contents only. It does not unpack archives, so it is a
//! demonstration and not a replacement for an antivirus program.

mod signatures; // written by Bitloom

use signatures::{scan_stream, Hit, SIGNATURES};
use std::fs::{self, File};
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};

/// Totals for the summary at the end.
#[derive(Default)]
struct Totals { files: u64, infected: u64, bytes: u64, errors: u64 }

/// Adds every ordinary file under a path to the list. Links and devices are skipped.
fn collect(path: &Path, top: bool, deep: bool, files: &mut Vec<PathBuf>, totals: &mut Totals) {
    let kind = match fs::symlink_metadata(path) {
        Ok(data) => data.file_type(),
        Err(problem) => return report(path, &problem, totals),
    };
    if kind.is_file() {
        files.push(path.to_path_buf());
    } else if kind.is_dir() && (top || deep) {
        match fs::read_dir(path) {
            Ok(entries) => {
                let mut inside = Vec::new();
                for entry in entries {
                    match entry {
                        Ok(entry) => inside.push(entry.path()),
                        // Counted as an error, so an incomplete scan never looks clean.
                        Err(problem) => report(path, &problem, totals),
                    }
                }
                inside.sort();
                for entry in inside { collect(&entry, false, deep, files, totals); }
            }
            Err(problem) => report(path, &problem, totals),
        }
    }
}

fn report(path: &Path, problem: &io::Error, totals: &mut Totals) {
    eprintln!("{}: {problem}", path.display());
    totals.errors += 1;
}

fn main() -> io::Result<()> {
    let (mut deep, mut infected_only, mut paths) = (false, false, Vec::new());
    for word in std::env::args_os().skip(1) {
        match word.to_str() {
            Some("-r") => deep = true,
            Some("-i") => infected_only = true,
            _ => paths.push(PathBuf::from(word)),
        }
    }
    if paths.is_empty() {
        eprintln!("usage: miniclam [-r] [-i] <file or folder>...");
        std::process::exit(2);
    }
    let (mut totals, mut files) = (Totals::default(), Vec::new());
    for path in &paths { collect(path, true, deep, &mut files, &mut totals); }

    let mut out = BufWriter::new(io::stdout().lock());
    // One small buffer is reused for every file. Files are read and searched in pieces.
    let (mut buffer, mut hits): (Vec<u8>, Vec<Hit>) = (Vec::new(), Vec::new());
    for path in &files {
        hits.clear();
        match File::open(path).and_then(|mut f| scan_stream(&mut f, &mut buffer, &mut hits)) {
            Ok(size) => totals.bytes += size as u64,
            Err(problem) => {
                report(path, &problem, &mut totals);
                continue;
            }
        }
        totals.files += 1;
        if hits.is_empty() {
            if !infected_only { writeln!(out, "{}: OK", path.display())?; }
            continue;
        }
        totals.infected += 1;
        // Name each signature once per file, however many times it appears.
        let mut found: Vec<u32> = hits.iter().map(|h| h.signature).collect();
        found.sort_unstable();
        found.dedup();
        for number in found {
            writeln!(out, "{}: {} FOUND", path.display(), SIGNATURES[number as usize].name)?;
        }
    }
    writeln!(out, "\n----------- SCAN SUMMARY -----------")?;
    writeln!(out, "Known signatures: {}", SIGNATURES.len())?;
    writeln!(out, "Scanned files: {}", totals.files)?;
    writeln!(out, "Infected files: {}", totals.infected)?;
    writeln!(out, "Data scanned: {:.2} MiB", totals.bytes as f64 / 1048576.0)?;
    out.flush()?;
    std::process::exit(if totals.errors > 0 { 2 } else { (totals.infected > 0) as i32 });
}
