#[allow(unused_assignments)]
#[inline]
fn phase_numerator(outcome: u64) -> i64 {
    let mut mask = outcome ^ 1957443057536u64;
    let mut negative = 0u64;
    let ax_0 = (mask >> 32) & 1;
    let by_0 = (mask >> 0) & 1;
    negative ^= ax_0 & by_0;
    mask ^= 134217728u64 ^ (ax_0 * 20804075844u64) ^ (by_0 * 309373969408u64);
    let ax_1 = (mask >> 8) & 1;
    let by_1 = (mask >> 10) & 1;
    negative ^= ax_1 & by_1;
    mask ^= 2147557376u64 ^ (ax_1 * 175998181964u64) ^ (by_1 * 2166433792u64);
    let ax_2 = (mask >> 23) & 1;
    let by_2 = (mask >> 1) & 1;
    negative ^= ax_2 & by_2;
    mask ^= 167772160u64 ^ (ax_2 * 569339675272u64) ^ (by_2 * 2336632094724u64);
    let ax_3 = (mask >> 5) & 1;
    let by_3 = (mask >> 11) & 1;
    negative ^= ax_3 & by_3;
    mask ^= 171801968640u64 ^ (ax_3 * 2373011055176u64) ^ (by_3 * 172473061376u64);
    let ax_4 = (mask >> 33) & 1;
    let by_4 = (mask >> 4) & 1;
    negative ^= ax_4 & by_4;
    mask ^= 549760008192u64 ^ (ax_4 * 3985884909572u64) ^ (by_4 * 828396281984u64);
    let ax_5 = (mask >> 36) & 1;
    let by_5 = (mask >> 6) & 1;
    negative ^= ax_5 & by_5;
    mask ^= 1100048564352u64 ^ (ax_5 * 1291396518028u64) ^ (by_5 * 1924720050304u64);
    let ax_6 = (mask >> 15) & 1;
    let by_6 = (mask >> 3) & 1;
    negative ^= ax_6 & by_6;
    mask ^= 274880204928u64 ^ (ax_6 * 2477162442884u64) ^ (by_6 * 309256999040u64);
    let ax_7 = (mask >> 18) & 1;
    let by_7 = (mask >> 12) & 1;
    negative ^= ax_7 & by_7;
    mask ^= 1100317130752u64 ^ (ax_7 * 3440020496900u64) ^ (by_7 * 1684466237440u64);
    let ax_8 = (mask >> 16) & 1;
    let by_8 = (mask >> 17) & 1;
    negative ^= ax_8 & by_8;
    mask ^= 18793627648u64 ^ (ax_8 * 2492883558532u64) ^ (by_8 * 568818401280u64);
    let ax_9 = (mask >> 19) & 1;
    let by_9 = (mask >> 14) & 1;
    negative ^= ax_9 & by_9;
    mask ^= 3333028839424u64 ^ (ax_9 * 3472682393732u64) ^ (by_9 * 3882839179264u64);
    let ax_10 = (mask >> 22) & 1;
    let by_10 = (mask >> 7) & 1;
    negative ^= ax_10 & by_10;
    mask ^= 137707388928u64 ^ (ax_10 * 449698594816u64) ^ (by_10 * 2336899465216u64);
    let ax_11 = (mask >> 26) & 1;
    let by_11 = (mask >> 2) & 1;
    negative ^= ax_11 & by_11;
    mask ^= 17179869696u64 ^ (ax_11 * 52262085120u64) ^ (by_11 * 3040838943232u64);
    let ax_12 = (mask >> 20) & 1;
    let by_12 = (mask >> 13) & 1;
    negative ^= ax_12 & by_12;
    mask ^= 188978561024u64 ^ (ax_12 * 1841771315712u64) ^ (by_12 * 189532209152u64);
    let ax_13 = (mask >> 24) & 1;
    let by_13 = (mask >> 9) & 1;
    negative ^= ax_13 & by_13;
    mask ^= 1101659111424u64 ^ (ax_13 * 3455703842816u64) ^ (by_13 * 1651448479744u64);
    let ax_14 = (mask >> 35) & 1;
    let by_14 = (mask >> 21) & 1;
    negative ^= ax_14 & by_14;
    mask ^= 2202244481024u64 ^ (ax_14 * 2890412326912u64) ^ (by_14 * 3301756108800u64);
    let ax_15 = (mask >> 41) & 1;
    let by_15 = (mask >> 31) & 1;
    negative ^= ax_15 & by_15;
    mask ^= 274877906944u64 ^ (ax_15 * 413826809856u64) ^ (by_15 * 292057776128u64);
    let ax_16 = (mask >> 37) & 1;
    let by_16 = (mask >> 27) & 1;
    negative ^= ax_16 & by_16;
    mask ^= 549755813888u64 ^ (ax_16 * 1924447338496u64) ^ (by_16 * 550829555712u64);
    let ax_17 = (mask >> 25) & 1;
    let by_17 = (mask >> 30) & 1;
    negative ^= ax_17 & by_17;
    mask ^= 274877906944u64 ^ (ax_17 * 292057776128u64) ^ (by_17 * 1374389534720u64);
    let ax_18 = (mask >> 34) & 1;
    let by_18 = (mask >> 28) & 1;
    negative ^= ax_18 & by_18;
    mask ^= 536870912u64 ^ (ax_18 * 550292684800u64) ^ (by_18 * 536870912u64);
    let ax_19 = (mask >> 29) & 1;
    let by_19 = (mask >> 38) & 1;
    negative ^= ax_19 & by_19;
    mask ^= 0u64 ^ (ax_19 * 1649267441664u64) ^ (by_19 * 0u64);
    let ax_20 = (mask >> 39) & 1;
    let by_20 = (mask >> 40) & 1;
    negative ^= ax_20 & by_20;
    mask ^= 0u64 ^ (ax_20 * 0u64) ^ (by_20 * 0u64);
    let magnitude = 2097152i64;
    if negative != 0 { -magnitude } else { magnitude }
}

#[no_mangle]
pub unsafe extern "C" fn phase_batch(input: *const u64, output: *mut i64, count: usize) {
    let input = std::slice::from_raw_parts(input, count);
    let output = std::slice::from_raw_parts_mut(output, count);
    for (outcome, result) in input.iter().zip(output.iter_mut()) {
        *result = phase_numerator(*outcome);
    }
}
