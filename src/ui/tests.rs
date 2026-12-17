use super::*;

const UUID: &str = "a1000000-0000-4000-8000-000000000001";
const OPENCODE: &str = "ses_0123456789abABCDEFGHIJKLMN";

#[test]
fn mask_handles_stored_and_unfiltered_commands() {
    let hidden = tr(" [arguments hidden]", " [参数已隐去]");
    for (cmd, program) in [
        ("export [hidden]", "export"),
        ("export GITHUB_TOKEN=x", "export"),
        ("mysql --password=hunter2", "mysql"),
        (
            "FOO=1 curl -u a:b https://x/AAAAAAAAAAAAAAAAAAAAAAAA",
            "curl",
        ),
        ("env FOO=1 exec /bin/tool --AUTH=x", "tool"),
    ] {
        assert_eq!(mask(cmd), format!("{program}{hidden}"), "{cmd}");
    }
    assert_eq!(mask("ls -la"), "ls -la");
}

#[test]
fn mask_exempts_only_whole_session_ids() {
    for cmd in [
        format!("claude --resume {UUID}"),
        format!("rxr resume {OPENCODE}  # opencode -s {OPENCODE}"),
        format!("opencode -s \"{OPENCODE}\""),
        format!("x={OPENCODE}_y"),
        format!("{OPENCODE}-{OPENCODE}"),
        format!("echo {UUID},{UUID}"),
        format!("curl -H X:{OPENCODE}"),
    ] {
        assert_eq!(mask(&cmd), cmd);
    }
    for value in [
        format!("ses_{}", "A".repeat(50)),
        format!("{}{}", "A".repeat(15), UUID),
        format!("{UUID}BBBBBBBBBB"),
        format!("X{OPENCODE}"),
        format!("{OPENCODE}_{}", &OPENCODE[4..]),
        format!("{OPENCODE}X"),
    ] {
        assert_eq!(
            mask(&format!("curl {value}")),
            tr("curl [arguments hidden]", "curl [参数已隐去]"),
            "{value}"
        );
    }
}

#[test]
fn when_is_seconds() {
    // Construct a local timestamp without changing the other test threads' TZ.
    let mut local: libc::tm = unsafe { std::mem::zeroed() };
    local.tm_year = 2026 - 1900;
    local.tm_mon = 10;
    local.tm_mday = 28;
    local.tm_hour = 7;
    local.tm_min = 8;
    local.tm_sec = 9;
    local.tm_isdst = -1;
    let stamp = unsafe { libc::mktime(&mut local) };
    assert_eq!(when(stamp as u64), "11-28 07:08:09");
    assert_eq!(when(0), "-");
}

#[test]
fn display_ids_disambiguates_across_panes_only_for_distinct_ids() {
    let session = |sid: &str| Row {
        kind: "codex".into(),
        sid: sid.into(),
        ..Row::default()
    };
    let mut panes = vec![
        ("block:a".into(), vec![session(UUID)]),
        ("block:b".into(), vec![session(UUID)]),
    ];
    assert_eq!(display_ids(&panes)[UUID], "a1000000");
    let other = "a1000000-0000-4000-8000-000000000002";
    panes[1].1.push(session(other));
    let ids = display_ids(&panes);
    assert_eq!(ids[UUID], UUID);
    assert_eq!(ids[other], other);
    assert_eq!(short_id(OPENCODE), "ses_01234567");
}

#[test]
fn display_sanitizes_controls_and_clips_by_characters() {
    assert_eq!(safe("a\x1b\x07\u{85}\u{202e}b"), "a????b");
    assert_eq!(width("\x1b[33m中文\x1b[0m a\u{301}"), 7);
    let row = Row {
        cmd: "列出所有文件".into(),
        n: 12,
        ..Row::default()
    };
    assert_eq!(clipped_cmd(&row, 8), "列出所… ×12");
}
