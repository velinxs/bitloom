// Runs the functions being judged. Started by judge.py, not by hand.
//
//   harness show <buffers>                 print the reference answer for each buffer
//   harness check <buffers>                compare everything with the reference
//   harness time <sample> <rounds> <seed>  time every version on the sample
//   harness pace <sample>                  time the reference on the sample's first part
//
// judge.py writes the lines above this file: REFERENCE, the function that defines correct
// behaviour; CHECKED, every function to compare with it; and VERSIONS, the ones to time.
use std::hint::black_box;
use std::time::Instant;

const PIECE: usize = 1 << 18; // each timed call gets 256 KiB

/// Splits a file of [length][bytes][length][bytes]... back into separate buffers.
fn buffers(data: &[u8]) -> Vec<&[u8]> {
    let (mut found, mut at) = (Vec::new(), 0);
    while at < data.len() {
        let size = u32::from_le_bytes(data[at..at + 4].try_into().unwrap()) as usize;
        found.push(&data[at + 4..at + 4 + size]);
        at += 4 + size;
    }
    found
}

fn main() {
    let words: Vec<String> = std::env::args().collect();
    let data = std::fs::read(&words[2]).unwrap();
    let (mut answer, mut right) = (Answer::default(), Answer::default());
    match words[1].as_str() {
        "show" => for b in buffers(&data) {
            REFERENCE(b, &mut answer);
            println!("{answer:?}");
        },
        // One line per checked function: ok, or the number of the first wrong buffer.
        "check" => {
            let mut wrong = vec![None; CHECKED.len()];
            // Each function keeps one Answer of its own for all buffers. If it forgets to
            // write or clear something, it is left with its own old result, never with the
            // right result of another function.
            let mut own: Vec<Answer> = CHECKED.iter().map(|_| Answer::default()).collect();
            for (i, b) in buffers(&data).iter().enumerate() {
                REFERENCE(b, &mut right);
                for ((function, bad), own) in CHECKED.iter().zip(&mut wrong).zip(&mut own) {
                    if bad.is_some() { continue; }
                    function(b, own);
                    if *own != right { *bad = Some(i); }
                }
            }
            for bad in wrong {
                match bad { Some(i) => println!("{i}"), None => println!("ok") }
            }
        }
        // One line per version: the nanoseconds of each round. First compares all versions
        // with the first one on the whole sample. Each round uses a new random order.
        "time" => {
            let (rounds, mut dice): (usize, u64) = (words[3].parse().unwrap(), words[4].parse().unwrap());
            dice |= 1;
            let mut own: Vec<Answer> = VERSIONS.iter().map(|_| Answer::default()).collect();
            for piece in data.chunks(PIECE) {
                VERSIONS[0](piece, &mut right);
                for (i, version) in VERSIONS.iter().enumerate() {
                    version(piece, &mut own[i]);
                    assert!(own[i] == right, "version {i} disagrees with version 0 on the sample");
                }
            }
            let mut order: Vec<usize> = (0..VERSIONS.len()).collect();
            let mut times = vec![Vec::new(); VERSIONS.len()];
            for round in 0..=rounds {
                for i in (1..order.len()).rev() {
                    dice ^= dice << 13;
                    dice ^= dice >> 7;
                    dice ^= dice << 17;
                    order.swap(i, (dice % (i as u64 + 1)) as usize);
                }
                for &i in &order {
                    let start = Instant::now();
                    for piece in data.chunks(PIECE) {
                        VERSIONS[i](black_box(piece), black_box(&mut answer));
                    }
                    let spent = start.elapsed().as_nanos();
                    if round > 0 { times[i].push(spent.to_string()); } // round 0 is a warm-up
                }
            }
            for t in times { println!("{}", t.join(" ")); }
        }
        _ => {
            let part = &data[..data.len().min(PIECE)];
            let start = Instant::now();
            REFERENCE(black_box(part), black_box(&mut answer));
            println!("{} {}", part.len(), start.elapsed().as_nanos());
        }
    }
}
