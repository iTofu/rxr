//! Paint a small Enter key on the first frame of the resumed session.
//! The longest still in the tape ends on that frame.
use super::Result;
use std::env;
use std::io::{self, Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};

const FPS: i32 = 25;
const WIDTH: usize = 1336;
const HEIGHT: usize = 604;
const KEY_W: usize = 56;
const KEY_H: usize = 48;
const LEFT: usize = 1280 - KEY_W;
const TOP: usize = 548 - KEY_H;

type Pixel = [f64; 4];
struct Style {
    lip: u32,
    border: u32,
    face: u32,
    glyph: u32,
    top: f64,
    bottom: f64,
}

const UP: Style = Style {
    lip: 0x21262d,
    border: 0x3d444d,
    face: 0x161b22,
    glyph: 0xe6edf3,
    top: 0.,
    bottom: 45.,
};
const DOWN: Style = Style {
    lip: 0x1f6feb,
    border: 0x58a6ff,
    face: 0x2f81f7,
    glyph: 0xffffff,
    top: 2.,
    bottom: 47.,
};

fn rounded(x: f64, y: f64, inset: f64, top: f64, bottom: f64) -> bool {
    let radius = 8. - inset;
    let dx = x - x.clamp(8., KEY_W as f64 - 8.);
    let dy = y - y.clamp(top + 8., bottom - 8.);
    dx * dx + dy * dy <= radius * radius
}

fn arrow(x: f64, y: f64) -> bool {
    // Relative to the left point of the return arrow.
    let segments = [
        (24., -13., 0., 13.),
        (0., 0., 24., 0.),
        (0., 0., 6., -6.),
        (0., 0., 6., 6.),
    ];
    segments.iter().any(|&(ax, ay, dx, dy)| {
        let t = (((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)).clamp(0., 1.);
        (x - ax - t * dx).powi(2) + (y - ay - t * dy).powi(2) <= 1.3 * 1.3
    })
}

fn color(style: &Style, x: f64, y: f64) -> Option<u32> {
    let (top, bottom) = (style.top, style.bottom);
    if rounded(x, y, 1., top, bottom) {
        let glyph = arrow(x - 16., y - (top + bottom) / 2. - 4.);
        return Some(if glyph { style.glyph } else { style.face });
    }
    if rounded(x, y, 0., top, bottom) {
        return Some(style.border);
    }
    rounded(x, y, 0., top, KEY_H as f64).then_some(style.lip)
}

fn tile(style: &Style) -> Vec<Pixel> {
    let mut pixels = vec![[0.; 4]; KEY_H * KEY_W];
    for (index, pixel) in pixels.iter_mut().enumerate() {
        for sample in 0..16 {
            let x = (index % KEY_W) as f64 + ((sample % 4) as f64 + 0.5) / 4.;
            let y = (index / KEY_W) as f64 + ((sample / 4) as f64 + 0.5) / 4.;
            let Some(rgb) = color(style, x, y) else {
                continue;
            };
            let [_, r, g, b] = rgb.to_be_bytes();
            for (channel, value) in pixel.iter_mut().zip([r, g, b, 1]) {
                *channel += f64::from(value) / 16.;
            }
        }
    }
    pixels
}

fn paint(frame: &mut [u8], offset: i32, tiles: &[Vec<Pixel>; 2]) {
    let opacity = match offset {
        -8..=-6 => f64::from(offset + 9) / 4.,
        -5..=9 => 1.,
        10..=13 => f64::from(14 - offset) / 5.,
        _ => return,
    };
    let pressed = (0..4).contains(&offset);
    for (index, pixel) in tiles[usize::from(pressed)].iter().enumerate() {
        let start = ((TOP + index / KEY_W) * WIDTH + LEFT + index % KEY_W) * 3;
        let retained = 1. - pixel[3] * opacity;
        for (channel, over) in frame[start..start + 3].iter_mut().zip(pixel) {
            *channel = (f64::from(*channel) * retained + over * opacity).round_ties_even() as u8;
        }
    }
}

fn enter_frame(src: &str) -> Result<i32> {
    if let Ok(value) = env::var("KEYCAP_ENTER_FRAME") {
        if !value.is_empty() {
            return Ok(value.parse()?);
        }
    }
    let output = Command::new("ffmpeg")
        .args([
            "-v",
            "error",
            "-i",
            src,
            "-vf",
            "scale=300:158,format=gray",
            "-f",
            "rawvideo",
            "-",
        ])
        .output()?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned().into());
    }
    let mut frames = output.stdout.chunks_exact(300 * 158);
    let mut previous = frames.next().ok_or("empty video")?;
    let mut best = (0, 0);
    let mut start = 0;
    for (i, frame) in (1..).zip(frames) {
        if frame.iter().zip(previous).any(|(a, b)| a.abs_diff(*b) > 6) {
            best = best.max((i - start, i));
            start = i;
        }
        previous = frame;
    }
    if best.0 * 2 < 7 * FPS {
        return Err("no 3.5 second still frame, set KEYCAP_ENTER_FRAME".into());
    }
    Ok(best.1)
}

fn stream(
    mut input: impl Read,
    mut output: impl Write,
    enter: i32,
    tiles: &[Vec<Pixel>; 2],
) -> io::Result<i32> {
    let mut frame = vec![0u8; WIDTH * HEIGHT * 3];
    let mut count = 0;
    while input.read(&mut frame[..1])? != 0 {
        input.read_exact(&mut frame[1..])?;
        paint(&mut frame, count - enter, tiles);
        output.write_all(&frame)?;
        count += 1;
    }
    Ok(count)
}

fn render_one(
    src: &str,
    encoding: &[&str],
    enter: i32,
    tiles: &[Vec<Pixel>; 2],
) -> Result<tempfile::TempPath> {
    let path = Path::new(src);
    let suffix = path.extension().unwrap().to_str().unwrap();
    let tmp = tempfile::Builder::new()
        .suffix(&format!(".{suffix}"))
        .tempfile_in(path.parent().unwrap())?
        .into_temp_path();
    let mut decoder = Command::new("ffmpeg")
        .args([
            "-v", "error", "-i", src, "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ])
        .stdout(Stdio::piped())
        .spawn()?;
    let result = Command::new("ffmpeg")
        .args([
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            &format!("{WIDTH}x{HEIGHT}"),
            "-r",
            &FPS.to_string(),
            "-i",
            "-",
        ])
        .args(encoding)
        .arg(&tmp)
        .stdin(Stdio::piped())
        .spawn();
    let mut encoder = match result {
        Ok(child) => child,
        Err(e) => {
            let _ = decoder.kill();
            let _ = decoder.wait();
            return Err(e.into());
        }
    };
    let count = stream(
        decoder.stdout.take().unwrap(),
        encoder.stdin.take().unwrap(),
        enter,
        tiles,
    );
    let decoded = decoder.wait()?;
    let encoded = encoder.wait()?;
    if !decoded.success() || !encoded.success() || !(0..count?).contains(&enter) {
        return Err(format!("failed to render {src}").into());
    }
    std::fs::set_permissions(&tmp, path.metadata()?.permissions())?;
    Ok(tmp)
}

pub fn render(base: &str) -> Result<()> {
    let gif = format!("{base}.gif");
    let mp4 = format!("{base}.mp4");
    let enter = enter_frame(&gif)?;
    let tiles = [tile(&UP), tile(&DOWN)];
    let first = render_one(
        &gif,
        &[
            "-filter_complex",
            "split[a][b];[a]palettegen=max_colors=256[p];[b][p]paletteuse",
        ],
        enter,
        &tiles,
    )?;
    let second = render_one(
        &mp4,
        &[
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-an",
        ],
        enter,
        &tiles,
    )?;
    first.persist(gif)?;
    second.persist(mp4)?;
    println!(
        "keycap: Enter at frame {enter} ({:.2} s), key at {LEFT},{TOP} {KEY_W}x{KEY_H}",
        f64::from(enter) / f64::from(FPS)
    );
    Ok(())
}
