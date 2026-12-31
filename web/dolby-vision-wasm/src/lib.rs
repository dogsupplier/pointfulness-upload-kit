//! Dolby Vision profile 8.4 RPU for the web maker (docs/). A thin wrapper around the
//! `dolby_vision` crate from dovi_tool (MIT, quietvoid), with the same settings as tiktok_make.py.
//! Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.
use dolby_vision::rpu::extension_metadata::blocks::{
    ExtMetadataBlock, ExtMetadataBlockLevel1, ExtMetadataBlockLevel6,
};
use dolby_vision::rpu::generate::{GenerateConfig, GenerateProfile, VideoShot};
use dolby_vision::rpu::vdr_dm_data::CmVersion;

static mut OUT: [u8; 4096] = [0; 4096];

#[no_mangle]
pub extern "C" fn out_ptr() -> *const u8 {
    &raw const OUT as *const u8
}

/// Writes the RPU NAL unit (no start code) for one frame of a shot to `out_ptr()` and returns its
/// size, or 0 if it failed. Levels are 12-bit PQ codes; `first` is 1 on a shot's first frame.
#[no_mangle]
pub extern "C" fn rpu(min_pq: u32, max_pq: u32, avg_pq: u32, first: u32) -> usize {
    let config = GenerateConfig {
        cm_version: CmVersion::V29,
        profile: GenerateProfile::Profile84,
        length: 2,
        level6: Some(ExtMetadataBlockLevel6 {
            max_display_mastering_luminance: 1000,
            min_display_mastering_luminance: 1,
            max_content_light_level: 1000,
            max_frame_average_light_level: 400,
        }),
        shots: vec![VideoShot {
            start: 0,
            duration: 2,
            metadata_blocks: vec![ExtMetadataBlock::Level1(ExtMetadataBlockLevel1::from_stats_cm_version(
                min_pq as u16,
                max_pq as u16,
                avg_pq as u16,
                CmVersion::V29,
            ))],
            ..Default::default()
        }],
        ..Default::default()
    };
    let Ok(list) = config.generate_rpu_list() else { return 0 };
    let Some(frame) = list.get(if first != 0 { 0 } else { 1 }) else { return 0 };
    match frame.write_hevc_unspec62_nalu() {
        Ok(nal) if nal.len() <= 4096 => {
            unsafe { std::ptr::copy_nonoverlapping(nal.as_ptr(), &raw mut OUT as *mut u8, nal.len()) };
            nal.len()
        }
        _ => 0,
    }
}
