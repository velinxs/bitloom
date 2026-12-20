// The code being replaced, and a bridge to the engine's Answer.
use super::common::Answer;

fn count_lines(data: &[u8]) -> u64 {
    data.iter().filter(|&&b| b == b'\n').count() as u64
}

pub fn original(input: &[u8], answer: &mut Answer) {
    answer.count = count_lines(input);
}
