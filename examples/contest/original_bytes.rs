// Passes the input to the C++ code being replaced, and puts its result in this engine's Answer.
use super::common::Answer;
extern "C" { fn count_lines(data: *const u8, n: usize) -> u64; }
pub fn original(input: &[u8], answer: &mut Answer) {
    answer.lines = unsafe { count_lines(input.as_ptr(), input.len()) };
}
