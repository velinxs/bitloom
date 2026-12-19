#[inline(always)]
fn numerator(input: u64) -> i64 {
    let p1 = ((input & 1u64).count_ones() & 1) ^ 0;
    let p2 = ((input & 2u64).count_ones() & 1) ^ 0;
    let p16 = ((input & 16u64).count_ones() & 1) ^ 0;
    let p32 = ((input & 32u64).count_ones() & 1) ^ 0;
    let p350258 = ((input & 350258u64).count_ones() & 1) ^ 0;
    let p70948084 = ((input & 70948084u64).count_ones() & 1) ^ 0;
    let p4294967552 = ((input & 4294967552u64).count_ones() & 1) ^ 0;
    let p12893330729 = ((input & 12893330729u64).count_ones() & 1) ^ 0;
    let p12964691306 = ((input & 12964691306u64).count_ones() & 1) ^ 0;
    let p68719476736 = ((input & 68719476736u64).count_ones() & 1) ^ 0;
    let p73023094840 = ((input & 73023094840u64).count_ones() & 1) ^ 0;
    let p73023166584 = ((input & 73023166584u64).count_ones() & 1) ^ 0;
    let p73023850878 = ((input & 73023850878u64).count_ones() & 1) ^ 0;
    let p74309414054 = ((input & 74309414054u64).count_ones() & 1) ^ 0;
    let p77309808920 = ((input & 77309808920u64).count_ones() & 1) ^ 0;
    let p81605134488 = ((input & 81605134488u64).count_ones() & 1) ^ 0;
    let p109616601650 = ((input & 109616601650u64).count_ones() & 1) ^ 0;
    let p219099546308 = ((input & 219099546308u64).count_ones() & 1) ^ 0;
    let p286929932724 = ((input & 286929932724u64).count_ones() & 1) ^ 0;
    let p623790616217 = ((input & 623790616217u64).count_ones() & 1) ^ 0;
    let p2272188645552 = ((input & 2272188645552u64).count_ones() & 1) ^ 0;
    let p4398046511456 = ((input & 352u64).count_ones() & 1) ^ 1;
    let p4398046512129 = ((input & 1025u64).count_ones() & 1) ^ 1;
    let p4398046514177 = ((input & 3073u64).count_ones() & 1) ^ 1;
    let p4398046543872 = ((input & 32768u64).count_ones() & 1) ^ 1;
    let p4398054899712 = ((input & 8388608u64).count_ones() & 1) ^ 1;
    let p4402341478400 = ((input & 4294967296u64).count_ones() & 1) ^ 1;
    let p4402367424531 = ((input & 4320913427u64).count_ones() & 1) ^ 1;
    let p4402413752354 = ((input & 4367241250u64).count_ones() & 1) ^ 1;
    let p4406636445696 = ((input & 8589934592u64).count_ones() & 1) ^ 1;
    let p4410940723256 = ((input & 12894212152u64).count_ones() & 1) ^ 1;
    let p4418241835480 = ((input & 20195324376u64).count_ones() & 1) ^ 1;
    let p4432474859962 = ((input & 34428348858u64).count_ones() & 1) ^ 1;
    let p4466775885703 = ((input & 68729374599u64).count_ones() & 1) ^ 1;
    let p4466838494659 = ((input & 68791983555u64).count_ones() & 1) ^ 1;
    let p4471069344040 = ((input & 73022832936u64).count_ones() & 1) ^ 1;
    let p4475360165914 = ((input & 77313654810u64).count_ones() & 1) ^ 1;
    let p4544424176960 = ((input & 146377665856u64).count_ones() & 1) ^ 1;
    let p4666535166064 = ((input & 268488654960u64).count_ones() & 1) ^ 1;
    let p6640047310035 = ((input & 2242000798931u64).count_ones() & 1) ^ 1;
    let p6803310391410 = ((input & 2405263880306u64).count_ones() & 1) ^ 1;
    let p7868305530836 = ((input & 3470259019732u64).count_ones() & 1) ^ 1;
    if ((p1 & p4402341478400) ^ (p2 & p4398054899712) ^ (p16 & p4406636445696) ^ (p32 & p4398046514177) ^ (p350258 & p4410940723256) ^ (p70948084 & p4432474859962) ^ (p4294967552 & p4398046512129) ^ (p12893330729 & p73023094840) ^ (p12964691306 & p4466838494659) ^ (p68719476736 & p4398046511456) ^ (p73023166584 & p77309808920) ^ (p73023850878 & p4402413752354) ^ (p74309414054 & p219099546308) ^ (p81605134488 & p4475360165914) ^ (p109616601650 & p6640047310035) ^ (p286929932724 & p4418241835480) ^ (p623790616217 & p7868305530836) ^ (p2272188645552 & p6803310391410) ^ (p4398046543872 & p4471069344040) ^ (p4402367424531 & p4466775885703) ^ (p4544424176960 & p4666535166064)) != 0 { -2097152 } else { 2097152 }
}
#[no_mangle]
pub unsafe extern "C" fn phase_batch(input: *const u64, output: *mut i64, count: usize) {
    let input = std::slice::from_raw_parts(input, count);
    let output = std::slice::from_raw_parts_mut(output, count);
    for (outcome, result) in input.iter().zip(output.iter_mut()) {
        *result = numerator(*outcome);
    }
}
