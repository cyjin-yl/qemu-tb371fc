// SPDX-License-Identifier: GPL-2.0-or-later
// Prints, as JSON, the words UniXNU's Rust a650-pm4 encoder writes for a
// marker CP_MEM_WRITE and an a6xx timestamp (CP_EVENT_WRITE CACHE_FLUSH_TS
// with IRQ). generate_a650_pm4_fixture.py builds it against a UniXNU
// checkout; the IOVAs are the ones test_adreno_a650_native_ring_fence.py maps.
use a650_pm4::Stream;

const MARKER_IOVA: u64 = 0x21000;
const MARKER: [u32; 2] = [0xa650_0c0d, 0x0c0d_a650];
const FENCE_IOVA: u64 = 0x20004;
const FENCE_VALUE: u32 = 2;

fn main() {
    let mut buffer = [0u32; 16];
    let mut stream = Stream::new(&mut buffer);
    stream.mem_write(MARKER_IOVA, &MARKER).expect("mem_write");
    stream.timestamp(FENCE_IOVA, FENCE_VALUE, true).expect("timestamp");
    let words: Vec<String> = stream.words().iter().map(|w| w.to_string()).collect();
    let marker: Vec<String> = MARKER.iter().map(|w| w.to_string()).collect();
    println!(
        "{{\"marker_iova\": {MARKER_IOVA}, \"marker\": [{}], \"fence_iova\": {FENCE_IOVA}, \"fence_value\": {FENCE_VALUE}, \"words\": [{}]}}",
        marker.join(", "),
        words.join(", ")
    );
}
