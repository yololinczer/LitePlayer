//! R2A/R2B-1 source models. Allocation-accounting bytes, never an RSS theorem.
use super::Error;
/// Scalar inventory from the closed R2A layout. These counts do not certify
/// bytes, AAC configuration, or source identity; admission must establish those.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Layout {
    pub samples: u64,
    pub timing: u64,
    pub chunks: u64,
    pub mapping: u64,
    pub edit_time: u64,
    pub min_delta: u64,
    pub small: u64,
    pub rate: u64,
}
fn add(a: u64, b: u64) -> Result<u64, Error> {
    a.checked_add(b)
        .ok_or(Error::PreparedResourceBudgetExceeded)
}
fn mul(a: u64, b: u64) -> Result<u64, Error> {
    a.checked_mul(b)
        .ok_or(Error::PreparedResourceBudgetExceeded)
}
fn sum(v: &[u64]) -> Result<u64, Error> {
    v.iter().try_fold(0, |a, &b| add(a, b))
}
fn alloc(n: u64) -> Result<u64, Error> {
    if n == 0 {
        Ok(0)
    } else {
        Ok(add(n, 4239)? / 4096 * 4096)
    }
}
fn fast(n: u64) -> Result<u64, Error> {
    sum(&[n, n / 16, 32])
}
fn growth(n: u64, w: u64) -> Result<(u64, u64), Error> {
    let (mut cap, mut overlap, mut entries) = (0, 0, 0);
    while entries < n {
        let next = fast(mul(add(entries, 1)?, w)?.max(mul(2, cap)?))?;
        overlap = overlap.max(add(alloc(cap)?, alloc(next)?)?);
        cap = next;
        entries = n.min(cap / w);
    }
    Ok((alloc(cap)?, overlap))
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct HardEstimate {
    pub mov_peak: u64,
    pub mov_retained: u64,
    pub swr_peak: u64,
    pub pcm_peak: u64,
    /// Reserved design amounts, not evidence of an implemented inspector.
    pub inspector_design_peak: u64,
    pub replay_design_retained: u64,
}
pub fn estimate(l: Layout) -> Result<HardEstimate, Error> {
    if !(1..=1_048_576).contains(&l.samples)
        || !(1..=l.samples).contains(&l.timing)
        || !(1..=l.samples).contains(&l.chunks)
        || !(1..=l.chunks).contains(&l.mapping)
        || !(1..=i32::MAX as u64).contains(&l.min_delta)
        || (l.timing == 1 && l.min_delta == 1)
        || l.edit_time > 1024
        || l.small > 4096
        || !matches!(l.rate, 44100 | 48000)
    {
        return Err(Error::PreparedLayoutUnsupported);
    }
    let Layout {
        samples: n,
        timing: t,
        chunks: c,
        mapping: r,
        edit_time: a,
        min_delta: d,
        small: s,
        rate,
        ..
    } = l;
    let objects = 600 + 536 + 872 + 104 + 1656 + 280 + 864 + 184 + 120 + 3 * 104 + 184;
    let fixed = add(
        sum(&[
            objects,
            mul(4, s)?,
            16 * 2 * 16,
            128 * 144,
            32768,
            2 * (2048 + 64),
        ])?,
        4095,
    )? / 4096
        * 4096;
    let sample = alloc(mul(n, 4)?)?;
    let chunk = alloc(mul(c, 8)?)?;
    let mapping = alloc(mul(r, 12)?)?;
    let edits = alloc(24)?;
    let timing = alloc(fast(mul(t, 8)?)?)?;
    let index = alloc(mul(n, 24)?)?;
    let expanded = alloc(fast(mul(n, 12)?)?)?;
    let probe = sum(&[fixed, alloc(32768)?, alloc(2112)?])?;
    let table = sum(&[
        fixed,
        sample,
        alloc(add(mul(n, 4)?, 64)?)?,
        chunk,
        mapping,
        edits,
        timing,
    ])?;
    let build = sum(&[
        fixed, sample, chunk, mapping, edits, timing, index, expanded,
    ])?;
    let (i, io) = growth(n, 24)?;
    let (j, jo) = growth(n, 12)?;
    let discarded = alloc(mul(n.min(add(a / d, 1)?), 8)?)?;
    let ranges = alloc(32)?;
    let shared = sum(&[
        fixed, sample, chunk, mapping, edits, index, expanded, ranges,
    ])?;
    let edit = add(
        shared,
        sum(&[io, j, discarded])?
            .max(sum(&[i, jo, discarded])?)
            .max(sum(&[i, j, mul(2, discarded)?])?),
    )?;
    let peak = probe.max(table).max(build).max(edit);
    let retained = sum(&[fixed, mapping, i, j, ranges])?;
    // No fabricated fixed project-state or opaque allowance is summed here.
    // These independently conditional terms need a complete lifetime/owner ledger
    // before they can be used to issue a production admission certificate.
    let swr = if rate == 44100 { 495_616 } else { 77_824 };
    Ok(HardEstimate {
        mov_peak: peak,
        mov_retained: retained,
        swr_peak: swr,
        pcm_peak: 184_320,
        inspector_design_peak: 2_138_112,
        replay_design_retained: 2_109_440,
    })
}
