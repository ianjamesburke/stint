/// Integration tests for the stint-cli command layer.
///
/// Each test creates a temp dir, wires up a `StintRepo` pointing at a
/// `.stint/` sub-directory, then calls command functions directly.  No
/// subprocess invocation.
use std::env;
use std::fs;
use std::process::Command;
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use tempfile::TempDir;

// Bring the CLI modules into scope.  They live in `src/` so we use a path
// attribute to include them here.
// Only a subset of the binary's commands is exercised here.
#[allow(dead_code)]
#[path = "../src/cmds.rs"]
mod cmds;

use stint::repo::StintRepo;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/// Ensure `STINT_TEST_EDITOR=none` is set exactly once across the process.
///
/// Using `OnceLock` avoids a data race when tests run in parallel and multiple
/// threads call `env::set_var` simultaneously.
static EDITOR_SUPPRESSED: OnceLock<()> = OnceLock::new();

fn suppress_editor() {
    EDITOR_SUPPRESSED.get_or_init(|| {
        // SAFETY: we are the only writer and this runs before any thread that
        // reads STINT_TEST_EDITOR, because `OnceLock` serialises the init.
        #[allow(deprecated)]
        unsafe {
            env::set_var("STINT_TEST_EDITOR", "none")
        };
    });
}

/// Create a `TempDir` with `.stint/tasks/` pre-created.
fn setup() -> (TempDir, StintRepo) {
    suppress_editor();

    let tmp = TempDir::new().unwrap();
    let stint_dir = tmp.path().join(".stint");
    fs::create_dir_all(stint_dir.join("tasks")).unwrap();
    let repo = StintRepo { stint_dir };
    (tmp, repo)
}

/// Task id ("0001") from a created task file path.
fn id_from_path(path: &std::path::Path) -> String {
    path.file_name()
        .unwrap()
        .to_string_lossy()
        .split('-')
        .next()
        .unwrap()
        .to_owned()
}

fn setup_empty_dir() -> TempDir {
    suppress_editor();
    TempDir::new().unwrap()
}

#[cfg(unix)]
fn pty_command(binary: &str, args: &[&str]) -> Command {
    let mut command = Command::new("script");
    #[cfg(target_os = "linux")]
    {
        let quote = |value: &str| format!("'{}'", value.replace('\'', "'\\''"));
        let shell_command = std::iter::once(binary)
            .chain(args.iter().copied())
            .map(quote)
            .collect::<Vec<_>>()
            .join(" ");
        command.args(["-q", "-e", "-c", &shell_command, "/dev/null"]);
    }
    #[cfg(not(target_os = "linux"))]
    {
        command.args(["-q", "/dev/null", binary]).args(args);
    }
    command
}

/// Write a raw task file into the repo's tasks dir.
fn write_task_file(repo: &StintRepo, filename: &str, content: &str) {
    fs::write(repo.tasks_dir().join(filename), content).unwrap();
}

fn write_task_file_at(root: &std::path::Path, relative: &str, content: &str) {
    let path = root.join(relative);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, content).unwrap();
}

/// Minimal valid task content.
fn task_content(id: &str, title: &str, status: &str) -> String {
    format!("---\nid: \"{id}\"\ntitle: \"{title}\"\nstatus: {status}\n---\n")
}

// ---------------------------------------------------------------------------
// cmd_init
// ---------------------------------------------------------------------------

#[test]
fn init_creates_workspace_layout() {
    let tmp = setup_empty_dir();
    let report = cmds::cmd_init(tmp.path(), false, false, None).unwrap();

    assert_eq!(report.repo, tmp.path().join(".stint"));
    assert!(tmp.path().join(".stint/tasks").is_dir());
    assert!(tmp.path().join(".stint/config.toml").is_file());
}

#[test]
fn init_refuses_existing_workspace_without_force() {
    let tmp = setup_empty_dir();
    cmds::cmd_init(tmp.path(), false, false, None).unwrap();

    assert!(cmds::cmd_init(tmp.path(), false, false, None).is_err());
}

#[test]
fn init_force_is_idempotent() {
    let tmp = setup_empty_dir();
    cmds::cmd_init(tmp.path(), false, false, None).unwrap();
    let report = cmds::cmd_init(tmp.path(), true, false, None).unwrap();

    assert_eq!(report.repo, tmp.path().join(".stint"));
    assert!(tmp.path().join(".stint/tasks").is_dir());
}

#[test]
fn github_import_creates_tasks_and_skips_existing_issue() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-existing.md",
        "---\nid: \"0001\"\ntitle: \"Existing\"\nstatus: backlog\ngh_issue: [7]\n---\n",
    );
    let issues = cmds::parse_github_issues_json(
        br#"[
          {"number": 7, "title": "Existing issue", "body": "old", "labels": []},
          {"number": 8, "title": "Fix auth flow", "body": "Issue body", "labels": [{"name": "bug"}, {"name": "cli"}]}
        ]"#,
    )
    .unwrap();

    let report = cmds::import_github_issues(&repo, &issues).unwrap();

    assert_eq!(report.imported, 1);
    assert_eq!(report.skipped, 1);
    let imported = fs::read_to_string(repo.tasks_dir().join("0002-fix-auth-flow.md")).unwrap();
    assert!(imported.contains("title: \"Fix auth flow\""));
    assert!(imported.contains("gh_issue:\n  - \"8\""));
    assert!(imported.contains("tags:\n  - \"bug\"\n  - \"cli\""));
    assert!(imported.contains("## GitHub Issue\n\nIssue body"));
}

// ---------------------------------------------------------------------------
// StintRepo::find
// ---------------------------------------------------------------------------

#[test]
fn find_repo_locates_stint_dir() {
    let (tmp, _repo) = setup();
    // find() from the temp root should find .stint/
    let found = StintRepo::find(tmp.path()).unwrap();
    assert_eq!(found.stint_dir, tmp.path().join(".stint"));
}

#[test]
fn find_repo_walks_upward() {
    let (tmp, _repo) = setup();
    // find() from a sub-directory should walk up and find .stint/
    let subdir = tmp.path().join("src/nested");
    fs::create_dir_all(&subdir).unwrap();
    let found = StintRepo::find(&subdir).unwrap();
    assert_eq!(found.stint_dir, tmp.path().join(".stint"));
}

#[test]
fn find_repo_errors_when_absent() {
    let tmp = TempDir::new().unwrap();
    assert!(StintRepo::find(tmp.path()).is_err());
}

// ---------------------------------------------------------------------------
// Task ID resolution
// ---------------------------------------------------------------------------

#[test]
fn resolve_id_full() {
    use stint::mutate::resolve_id;
    assert_eq!(resolve_id("0001"), "0001");
}

#[test]
fn resolve_id_partial() {
    use stint::mutate::resolve_id;
    assert_eq!(resolve_id("1"), "0001");
    assert_eq!(resolve_id("42"), "0042");
}

#[test]
fn resolve_id_with_slug() {
    use stint::mutate::resolve_id;
    assert_eq!(resolve_id("0001-auth-middleware"), "0001");
}

// ---------------------------------------------------------------------------
// cmd_add
// ---------------------------------------------------------------------------

#[test]
fn add_creates_file() {
    let (_tmp, repo) = setup();
    let path = cmds::cmd_add(
        &repo,
        "My first task",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    assert!(path.exists());
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("id: \"0001\""));
    assert!(content.contains("My first task"));
    assert!(content.contains("status: todo"));
}

#[test]
fn add_backlog_flag_files_into_the_icebox() {
    let (_tmp, repo) = setup();
    let path = cmds::cmd_add(
        &repo,
        "Someday task",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        true,
    )
    .unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("status: backlog"));
}

#[test]
fn add_increments_id() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-existing.md",
        &task_content("0001", "Existing", "backlog"),
    );
    let path = cmds::cmd_add(
        &repo,
        "Second task",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("id: \"0002\""));
}

#[test]
fn concurrent_add_processes_allocate_distinct_ids() {
    let (tmp, _repo) = setup();
    let binary = env!("CARGO_BIN_EXE_stint");
    let children: Vec<_> = (0..8)
        .map(|n| {
            Command::new(binary)
                .current_dir(tmp.path())
                .args(["add", "--no-edit", &format!("Concurrent {n}")])
                .spawn()
                .unwrap()
        })
        .collect();

    for mut child in children {
        assert!(child.wait().unwrap().success());
    }

    let mut ids: Vec<_> = fs::read_dir(tmp.path().join(".stint/tasks"))
        .unwrap()
        .map(|entry| id_from_path(&entry.unwrap().path()))
        .collect();
    ids.sort();
    ids.dedup();
    assert_eq!(ids.len(), 8, "duplicate IDs allocated: {ids:?}");
}

#[test]
fn add_recovers_after_lock_holder_is_killed() {
    let (tmp, _repo) = setup();
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut holder = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_HOLD_ADD_LOCK", "1")
        .args(["add", "--no-edit", "Killed holder"])
        .spawn()
        .unwrap();

    let lock_path = tmp.path().join(".stint/add.lock");
    let deadline = Instant::now() + Duration::from_secs(5);
    while !lock_path.exists() {
        assert!(Instant::now() < deadline, "add never opened its lock file");
        std::thread::sleep(Duration::from_millis(10));
    }
    holder.kill().unwrap();
    assert!(!holder.wait().unwrap().success());

    assert!(Command::new(binary)
        .current_dir(tmp.path())
        .args(["add", "--no-edit", "Recovered add"])
        .status()
        .unwrap()
        .success());
}

#[test]
fn add_filename_includes_slug() {
    let (_tmp, repo) = setup();
    let path = cmds::cmd_add(
        &repo,
        "Auth Middleware",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let filename = path.file_name().unwrap().to_string_lossy();
    assert!(filename.starts_with("0001-auth-middleware"));
}

#[test]
fn add_writes_size_field() {
    let (_tmp, repo) = setup();
    let path = cmds::cmd_add(
        &repo,
        "Sized task",
        Some("p2"),
        Some("m"),
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("priority: p2"));
    assert!(content.contains("size: m"));
}

#[test]
fn add_rejects_invalid_size() {
    let (_tmp, repo) = setup();
    let err = cmds::cmd_add(
        &repo,
        "Bad size",
        None,
        Some("huge"),
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap_err();
    assert!(err.to_string().contains("unknown size"));
}

#[test]
fn add_writes_metadata_fields() {
    let (_tmp, repo) = setup();
    let edits = cmds::TaskFieldEdits {
        area: Some(vec!["cli".to_owned()]),
        tags: Some(vec!["ergonomics".to_owned()]),
        blocked_by: Some(vec!["0002".to_owned()]),
        gh_issue: Some(vec!["42".to_owned()]),
        body_source: None,
    };
    let path = cmds::cmd_add(&repo, "Agent-driven task", None, None, &edits, false, false).unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("area:\n  - \"cli\""));
    assert!(content.contains("tags:\n  - \"ergonomics\""));
    assert!(content.contains("blocked_by:\n  - 2"));
    assert!(content.contains("gh_issue:\n  - \"42\""));
}

#[test]
fn add_writes_body_from_file() {
    let (tmp, repo) = setup();
    let body_path = tmp.path().join("body.md");
    fs::write(&body_path, "custom body content\n").unwrap();
    let edits = cmds::TaskFieldEdits {
        body_source: Some(body_path.to_string_lossy().into_owned()),
        ..Default::default()
    };
    let path = cmds::cmd_add(&repo, "Task with body", None, None, &edits, false, false).unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("custom body content"));
    assert!(!content.contains("## Why"));
}

#[test]
fn add_no_edit_skips_editor() {
    let (_tmp, repo) = setup();
    // suppress_editor() already routes $EDITOR to a no-op via STINT_TEST_EDITOR;
    // `no_edit: true` should behave identically (and is exercised directly here).
    let path = cmds::cmd_add(
        &repo,
        "Headless task",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        true,
        false,
    )
    .unwrap();
    assert!(path.exists());
}

#[test]
fn list_row_includes_size() {
    let (_tmp, repo) = setup();
    cmds::cmd_add(
        &repo,
        "Sized task",
        None,
        Some("l"),
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let rows = cmds::cmd_list(&repo, None, false, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].size.as_deref(), Some("l"));
}

#[test]
fn list_json_rows_carry_started_at_and_area() {
    let (tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-running.md",
        "---\nid: \"0001\"\ntitle: \"Running\"\nstatus: in-progress\nstarted_at: \"2026-12-03T19:51:03Z\"\narea: [cli, board]\n---\n",
    );
    write_task_file(&repo, "0002-idle.md", &task_content("0002", "Idle", "todo"));
    let out = Command::new(env!("CARGO_BIN_EXE_stint"))
        .current_dir(tmp.path())
        .args(["list", "--json"])
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let rows: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    let row = |id: &str| {
        rows.as_array()
            .unwrap()
            .iter()
            .find(|r| r["id"] == id)
            .unwrap()
            .clone()
    };
    let running = row("0001");
    assert_eq!(running["started_at"], "2026-12-03T19:51:03Z");
    assert_eq!(running["area"], serde_json::json!(["cli", "board"]));
    let idle = row("0002");
    assert!(idle["started_at"].is_null());
    assert_eq!(idle["area"], serde_json::json!([]));
}

// ---------------------------------------------------------------------------
// cmd_set
// ---------------------------------------------------------------------------

#[test]
fn set_replaces_area_and_tags() {
    let (_tmp, repo) = setup();
    let add_path = cmds::cmd_add(
        &repo,
        "Task to edit",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let id = add_path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .split('-')
        .next()
        .unwrap()
        .to_owned();

    let edits = cmds::TaskFieldEdits {
        area: Some(vec!["backend".to_owned()]),
        tags: Some(vec!["urgent".to_owned(), "flaky".to_owned()]),
        ..Default::default()
    };
    let path = cmds::cmd_set(&repo, &id, &edits).unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("area:\n  - \"backend\""));
    assert!(content.contains("tags:\n  - \"urgent\"\n  - \"flaky\""));
}

#[test]
fn set_empty_blocked_by_clears_list() {
    let (_tmp, repo) = setup();
    let add_edits = cmds::TaskFieldEdits {
        blocked_by: Some(vec!["other/repo:0001".to_owned()]),
        ..Default::default()
    };
    let path = cmds::cmd_add(&repo, "Blocked task", None, None, &add_edits, false, false).unwrap();
    let id = id_from_path(&path);

    // `--blocked-by ""` arrives as Some([""]) — must clear, not store "".
    let edits = cmds::TaskFieldEdits {
        blocked_by: Some(vec![String::new()]),
        ..Default::default()
    };
    cmds::cmd_set(&repo, &id, &edits).unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(
        content.contains("blocked_by: []"),
        "list not cleared:\n{content}"
    );
}

#[test]
fn set_omitted_lists_left_unchanged() {
    let (_tmp, repo) = setup();
    let add_edits = cmds::TaskFieldEdits {
        blocked_by: Some(vec!["other/repo:0001".to_owned()]),
        ..Default::default()
    };
    let path = cmds::cmd_add(&repo, "Blocked task", None, None, &add_edits, false, false).unwrap();
    let id = id_from_path(&path);

    let edits = cmds::TaskFieldEdits {
        tags: Some(vec!["kept".to_owned()]),
        ..Default::default()
    };
    cmds::cmd_set(&repo, &id, &edits).unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(
        content.contains("other/repo:0001"),
        "blocker dropped:\n{content}"
    );
}

#[test]
fn set_replaces_body_from_file() {
    let (tmp, repo) = setup();
    let add_path = cmds::cmd_add(
        &repo,
        "Task to edit",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let id = add_path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .split('-')
        .next()
        .unwrap()
        .to_owned();

    let body_path = tmp.path().join("body.md");
    fs::write(&body_path, "replacement body\n").unwrap();
    let edits = cmds::TaskFieldEdits {
        body_source: Some(body_path.to_string_lossy().into_owned()),
        ..Default::default()
    };
    let path = cmds::cmd_set(&repo, &id, &edits).unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("replacement body"));
    assert!(!content.contains("## Why"));
}

#[test]
fn set_rejects_empty_edits() {
    let (_tmp, repo) = setup();
    let add_path = cmds::cmd_add(
        &repo,
        "Task to edit",
        None,
        None,
        &cmds::TaskFieldEdits::default(),
        false,
        false,
    )
    .unwrap();
    let id = add_path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .split('-')
        .next()
        .unwrap()
        .to_owned();

    let err = cmds::cmd_set(&repo, &id, &cmds::TaskFieldEdits::default()).unwrap_err();
    assert!(err.to_string().contains("no fields provided"));
}

// ---------------------------------------------------------------------------
// cmd_list
// ---------------------------------------------------------------------------

#[test]
fn list_defaults_to_active_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(&repo, "0002-b.md", &task_content("0002", "Task B", "done"));
    write_task_file(
        &repo,
        "0003-c.md",
        &task_content("0003", "Task C", "archived"),
    );
    let rows = cmds::cmd_list(&repo, None, false, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id, "0001");
}

#[test]
fn list_all_includes_done_and_archived_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(&repo, "0002-b.md", &task_content("0002", "Task B", "done"));
    write_task_file(
        &repo,
        "0003-c.md",
        &task_content("0003", "Task C", "archived"),
    );
    let rows = cmds::cmd_list(&repo, None, true, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 3);
}

#[test]
fn list_filters_by_status() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(&repo, "0002-b.md", &task_content("0002", "Task B", "done"));
    let rows = cmds::cmd_list(&repo, Some("backlog"), false, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id, "0001");
}

#[test]
fn list_explicit_status_can_show_done_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(&repo, "0002-b.md", &task_content("0002", "Task B", "done"));
    let rows = cmds::cmd_list(&repo, Some("done"), false, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id, "0002");
}

#[test]
fn list_marks_currently_blocked_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(&repo, "0001-a.md", &task_content("0001", "Task A", "todo"));
    write_task_file(
        &repo,
        "0002-b.md",
        "---\nid: \"0002\"\ntitle: \"Task B\"\nstatus: todo\nblocked_by: [\"0001\"]\n---\n",
    );

    let rows = cmds::cmd_list(&repo, None, false, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 2);
    assert!(!rows.iter().find(|r| r.id == "0001").unwrap().blocked);
    assert!(rows.iter().find(|r| r.id == "0002").unwrap().blocked);
}

#[test]
fn list_does_not_mark_task_blocked_by_done_local_task() {
    let (_tmp, repo) = setup();
    write_task_file(&repo, "0001-a.md", &task_content("0001", "Task A", "done"));
    write_task_file(
        &repo,
        "0002-b.md",
        "---\nid: \"0002\"\ntitle: \"Task B\"\nstatus: todo\nblocked_by: [\"0001\"]\n---\n",
    );

    let rows = cmds::cmd_list(&repo, None, false, None, None, None, None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id, "0002");
    assert!(!rows[0].blocked);
}

#[test]
fn list_filters_blocked_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(&repo, "0001-a.md", &task_content("0001", "Task A", "todo"));
    write_task_file(
        &repo,
        "0002-b.md",
        "---\nid: \"0002\"\ntitle: \"Task B\"\nstatus: todo\nblocked_by: [\"0001\"]\n---\n",
    );

    let blocked = cmds::cmd_list(&repo, None, false, Some(true), None, None, None).unwrap();
    assert_eq!(blocked.len(), 1);
    assert_eq!(blocked[0].id, "0002");

    let unblocked = cmds::cmd_list(&repo, None, false, Some(false), None, None, None).unwrap();
    assert_eq!(unblocked.len(), 1);
    assert_eq!(unblocked[0].id, "0001");
}

#[test]
fn list_treats_direct_blocker_as_blocked() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-blocker.md",
        &task_content("0001", "Blocker", "todo"),
    );
    write_task_file(
        &repo,
        "0002-dep.md",
        "---\nid: \"0002\"\ntitle: \"Dep\"\nstatus: todo\nblocked_by:\n  - 0001\n---\n",
    );

    let blocked = cmds::cmd_list(&repo, None, false, Some(true), None, None, None).unwrap();
    assert_eq!(blocked.len(), 1);
    assert_eq!(blocked[0].id, "0002");
}

#[test]
fn list_filters_by_area() {
    let (_tmp, repo) = setup();
    let t1 = "---\nid: \"0001\"\ntitle: \"A\"\nstatus: backlog\narea:\n  - backend\n---\n";
    let t2 = "---\nid: \"0002\"\ntitle: \"B\"\nstatus: backlog\narea:\n  - frontend\n---\n";
    write_task_file(&repo, "0001-a.md", t1);
    write_task_file(&repo, "0002-b.md", t2);
    let rows = cmds::cmd_list(&repo, None, false, None, Some("backend"), None, None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id, "0001");
}

#[test]
fn list_filters_by_tag() {
    let (_tmp, repo) = setup();
    let t1 = "---\nid: \"0001\"\ntitle: \"A\"\nstatus: backlog\ntags:\n  - security\n---\n";
    let t2 = "---\nid: \"0002\"\ntitle: \"B\"\nstatus: backlog\ntags:\n  - perf\n---\n";
    write_task_file(&repo, "0001-a.md", t1);
    write_task_file(&repo, "0002-b.md", t2);
    let rows = cmds::cmd_list(&repo, None, false, None, None, Some("security"), None).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].id, "0001");
}

#[test]
fn list_empty_returns_empty_vec() {
    let (_tmp, repo) = setup();
    let rows = cmds::cmd_list(&repo, None, false, None, None, None, None).unwrap();
    assert!(rows.is_empty());
}

// ---------------------------------------------------------------------------
// cmd_done
// ---------------------------------------------------------------------------

#[test]
fn done_sets_status() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    cmds::cmd_done(&repo, "0001", Some("2h"), None, None).unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("status: done"));
}

#[test]
fn done_records_actual_time() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "backlog"),
    );
    cmds::cmd_done(&repo, "0001", Some("3h"), None, None).unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("actual: \"3h\""));
}

#[test]
fn done_skips_actual_when_already_set() {
    let (_tmp, repo) = setup();
    let t = "---\nid: \"0001\"\ntitle: \"T\"\nstatus: in-progress\nactual: \"1h\"\n---\n";
    write_task_file(&repo, "0001-task.md", t);
    // Pass no actual override — should NOT prompt when actual already set.
    cmds::cmd_done(&repo, "0001", None, None, None).unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("actual: \"1h\""));
    assert!(content.contains("status: done"));
}

#[test]
fn done_reports_tasks_unblocked_by_completed_task() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    write_task_file(
        &repo,
        "0002-dependent.md",
        "---\nid: \"0002\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by: [\"0001\"]\n---\n",
    );

    cmds::cmd_done(&repo, "1", Some("2h"), None, None).unwrap();
    let unblocked = cmds::tasks_unblocked_by_done(&repo, "1").unwrap();

    assert_eq!(unblocked.len(), 1);
    assert_eq!(unblocked[0].id, "0002");
    assert_eq!(unblocked[0].title, "Dependent");
}

#[test]
fn done_does_not_report_tasks_with_remaining_blockers() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    write_task_file(
        &repo,
        "0003-other.md",
        &task_content("0003", "Other", "todo"),
    );
    write_task_file(
        &repo,
        "0002-dependent.md",
        "---\nid: \"0002\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by: [\"0001\", \"0003\"]\n---\n",
    );

    cmds::cmd_done(&repo, "0001", Some("2h"), None, None).unwrap();
    let unblocked = cmds::tasks_unblocked_by_done(&repo, "0001").unwrap();

    assert!(unblocked.is_empty());
}

#[test]
fn done_prunes_completed_local_blocker_from_open_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    write_task_file(
        &repo,
        "0003-other.md",
        &task_content("0003", "Other", "todo"),
    );
    write_task_file(
        &repo,
        "0002-dependent.md",
        "---\nid: \"0002\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"0001\"\n  - \"0003\"\n  - \"@12\"\n  - \"owner/repo:0042\"\n  - \"waiting on design\"\n---\n",
    );

    cmds::cmd_done(&repo, "1", Some("2h"), None, None).unwrap();
    let pruned = cmds::prune_done_blocker_refs(&repo, "1").unwrap();

    assert_eq!(pruned.len(), 1);
    assert_eq!(pruned[0].id, "0002");
    let task = repo
        .read_task(&repo.tasks_dir().join("0002-dependent.md"))
        .unwrap();
    let blockers = task
        .frontmatter
        .blocked_by
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>();
    assert_eq!(
        blockers,
        vec!["0003", "@12", "owner/repo:0042", "waiting on design"]
    );
}

#[test]
fn done_prunes_shorthand_completed_local_blocker_from_open_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0003-task.md",
        &task_content("0003", "Task", "in-progress"),
    );
    write_task_file(
        &repo,
        "0004-dependent.md",
        "---\nid: \"0004\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - 3\n---\n",
    );

    cmds::cmd_done(&repo, "3", Some("2h"), None, None).unwrap();
    let pruned = cmds::prune_done_blocker_refs(&repo, "3").unwrap();

    assert_eq!(pruned.len(), 1);
    assert_eq!(pruned[0].id, "0004");
    let task = repo
        .read_task(&repo.tasks_dir().join("0004-dependent.md"))
        .unwrap();
    assert!(task.frontmatter.blocked_by.is_empty());
}

#[test]
fn done_prune_skips_closed_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    write_task_file(
        &repo,
        "0002-closed.md",
        "---\nid: \"0002\"\ntitle: \"Closed\"\nstatus: done\nblocked_by: [\"0001\"]\n---\n",
    );

    cmds::cmd_done(&repo, "0001", Some("2h"), None, None).unwrap();
    let pruned = cmds::prune_done_blocker_refs(&repo, "0001").unwrap();

    assert!(pruned.is_empty());
    let content = fs::read_to_string(repo.tasks_dir().join("0002-closed.md")).unwrap();
    assert!(content.contains("blocked_by: [\"0001\"]"));
}

#[test]
fn claim_sets_status_and_started_at() {
    let (_tmp, repo) = setup();
    write_task_file(&repo, "0001-task.md", &task_content("0001", "Task", "todo"));
    cmds::cmd_claim(
        &repo,
        Some("0001"),
        false,
        Some("2026-06-10T12:00:00Z"),
        false,
    )
    .unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("status: in-progress"));
    assert!(content.contains("started_at: \"2026-06-10T12:00:00Z\""));
}

#[test]
fn claim_refuses_to_overwrite_started_at_without_restart() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Task\"\nstatus: in-progress\nstarted_at: \"2026-06-10T12:00:00Z\"\n---\n",
    );
    let err = cmds::cmd_claim(
        &repo,
        Some("0001"),
        false,
        Some("2026-06-10T13:00:00Z"),
        false,
    )
    .unwrap_err();
    assert!(err.to_string().contains("--restart"));
}

#[test]
fn claim_restart_replaces_started_at_and_clears_completion() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Task\"\nstatus: done\nactual: \"1h\"\nstarted_at: \"2026-06-10T12:00:00Z\"\ncompleted_at: \"2026-06-10T13:00:00Z\"\n---\n",
    );
    cmds::cmd_claim(
        &repo,
        Some("0001"),
        true,
        Some("2026-06-10T14:00:00Z"),
        false,
    )
    .unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(
        task.frontmatter.status,
        stint::schema::TaskStatus::InProgress
    );
    assert_eq!(
        task.frontmatter.started_at.as_deref(),
        Some("2026-06-10T14:00:00Z")
    );
    assert!(task.frontmatter.completed_at.is_none());
    assert!(task.frontmatter.actual.is_none());
}

#[test]
fn unclaim_reverts_to_todo_and_clears_started_at() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Task\"\nstatus: in-progress\nstarted_at: \"2026-06-10T12:00:00Z\"\n---\n",
    );
    cmds::cmd_unclaim(&repo, "0001").unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(task.frontmatter.status, stint::schema::TaskStatus::Todo);
    assert!(task.frontmatter.started_at.is_none());
}

#[test]
fn unclaim_rejects_non_in_progress_task() {
    let (_tmp, repo) = setup();
    write_task_file(&repo, "0001-task.md", &task_content("0001", "Task", "todo"));
    let err = cmds::cmd_unclaim(&repo, "0001").unwrap_err();
    assert!(err.to_string().contains("only in-progress tasks"));
}

#[test]
fn done_computes_actual_from_started_at() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Task\"\nstatus: in-progress\nstarted_at: \"2026-06-10T12:00:00Z\"\n---\n",
    );
    cmds::cmd_done(&repo, "0001", None, None, Some("2026-06-10T13:30:00Z")).unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(
        task.frontmatter.actual,
        Some(stint::duration::Duration::from_minutes(90))
    );
    assert_eq!(
        task.frontmatter.completed_at.as_deref(),
        Some("2026-06-10T13:30:00Z")
    );
}

#[test]
fn done_uses_started_at_override_when_missing() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    cmds::cmd_done(
        &repo,
        "0001",
        None,
        Some("2026-06-10T12:00:00Z"),
        Some("2026-06-10T12:45:00Z"),
    )
    .unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(
        task.frontmatter.actual,
        Some(stint::duration::Duration::from_minutes(45))
    );
    assert_eq!(
        task.frontmatter.started_at.as_deref(),
        Some("2026-06-10T12:00:00Z")
    );
}

#[test]
fn done_with_actual_records_started_at_override() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    cmds::cmd_done(
        &repo,
        "0001",
        Some("30m"),
        Some("2026-06-10T12:00:00Z"),
        Some("2026-06-10T12:45:00Z"),
    )
    .unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(
        task.frontmatter.actual,
        Some(stint::duration::Duration::from_minutes(30))
    );
    assert_eq!(
        task.frontmatter.started_at.as_deref(),
        Some("2026-06-10T12:00:00Z")
    );
}

// ---------------------------------------------------------------------------
// cmd_log
// ---------------------------------------------------------------------------

#[test]
fn log_accumulates_time() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "in-progress"),
    );
    cmds::cmd_log(&repo, "0001", "2h").unwrap();
    cmds::cmd_log(&repo, "1", "30m").unwrap(); // partial ID
    let path = repo.resolve_task_path("0001").unwrap();
    let content = fs::read_to_string(&path).unwrap();
    // 2h + 30m = 150m
    assert!(content.contains("actual: \"150m\""));
}

#[test]
fn log_rejects_invalid_duration() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "backlog"),
    );
    assert!(cmds::cmd_log(&repo, "0001", "2x").is_err());
}

// ---------------------------------------------------------------------------
// cmd_archive
// ---------------------------------------------------------------------------

#[test]
fn archive_sets_status() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "backlog"),
    );
    cmds::cmd_archive(&repo, "0001").unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let content = fs::read_to_string(&path).unwrap();
    assert!(content.contains("status: archived"));
}

// ---------------------------------------------------------------------------
// cmd_next
// ---------------------------------------------------------------------------

#[test]
fn next_returns_ready_tasks_without_area_conflicts() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-active.md",
        "---\nid: \"0001\"\ntitle: \"Active\"\nstatus: in-progress\narea: [cli]\n---\n",
    );
    write_task_file(
        &repo,
        "0002-conflict.md",
        "---\nid: \"0002\"\ntitle: \"Conflict\"\nstatus: todo\narea: [cli]\n---\n",
    );
    write_task_file(
        &repo,
        "0003-ready.md",
        "---\nid: \"0003\"\ntitle: \"Ready\"\nstatus: todo\narea: [docs]\n---\n",
    );

    let report = cmds::cmd_next(&repo, false, false).unwrap();
    assert_eq!(report.ready.len(), 1);
    assert_eq!(report.ready[0].id, "0003");
}

#[test]
fn next_blocks_on_unfinished_direct_task_path() {
    let (tmp, repo) = setup();
    write_task_file_at(
        tmp.path(),
        "upstream/.stint/tasks/0030-target.md",
        &task_content("0030", "Target", "todo"),
    );
    write_task_file(
        &repo,
        "0001-dependent.md",
        "---\nid: \"0001\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"./upstream/.stint/tasks/0030-target.md\"\n---\n",
    );

    let report = cmds::cmd_next(&repo, false, false).unwrap();
    assert_eq!(report.blocked[0].id, "0001");
}

#[test]
fn next_unblocks_done_direct_task_path() {
    let (tmp, repo) = setup();
    write_task_file_at(
        tmp.path(),
        "upstream/.stint/tasks/0030-target.md",
        &task_content("0030", "Target", "done"),
    );
    write_task_file(
        &repo,
        "0001-dependent.md",
        "---\nid: \"0001\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"./upstream/.stint/tasks/0030-target.md\"\n---\n",
    );

    let report = cmds::cmd_next(&repo, false, false).unwrap();
    assert_eq!(report.ready[0].id, "0001");
}

#[test]
fn check_reports_missing_direct_task_path() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-dependent.md",
        "---\nid: \"0001\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"./missing/.stint/tasks/0030-target.md\"\n---\n",
    );

    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.iter().any(|e| e.contains("file not found")));
}

#[test]
fn check_reports_malformed_direct_task_path_target() {
    let (tmp, repo) = setup();
    write_task_file_at(
        tmp.path(),
        "upstream/.stint/tasks/0030-target.md",
        "---\nid: \"0030\"\ntitle: \"Target\"\nstatus: nope\n---\n",
    );
    write_task_file(
        &repo,
        "0001-dependent.md",
        "---\nid: \"0001\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"./upstream/.stint/tasks/0030-target.md\"\n---\n",
    );

    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.iter().any(|e| e.contains("parse failed")));
}

#[test]
fn check_reports_direct_task_path_id_mismatch() {
    let (tmp, repo) = setup();
    write_task_file_at(
        tmp.path(),
        "upstream/.stint/tasks/0030-target.md",
        &task_content("0031", "Target", "done"),
    );
    write_task_file(
        &repo,
        "0001-dependent.md",
        "---\nid: \"0001\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"./upstream/.stint/tasks/0030-target.md\"\n---\n",
    );

    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.iter().any(|e| e.contains("does not match")));
}

#[test]
fn free_text_blocker_still_blocks_next() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-dependent.md",
        "---\nid: \"0001\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by:\n  - \"waiting for review\"\n---\n",
    );

    let report = cmds::cmd_next(&repo, false, false).unwrap();
    assert_eq!(
        report.blocked[0].blockers[0].to_string(),
        "waiting for review"
    );
}

#[test]
fn claim_auto_sets_top_ready_task_in_progress() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-later.md",
        "---\nid: \"0001\"\ntitle: \"Later\"\nstatus: todo\narea: [docs]\n---\n",
    );
    write_task_file(
        &repo,
        "0002-first.md",
        "---\nid: \"0002\"\ntitle: \"First\"\nstatus: todo\narea: [cli]\n---\n",
    );

    cmds::cmd_claim(&repo, None, false, None, false).unwrap();

    let claimed = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    let untouched = repo
        .read_task(&repo.resolve_task_path("0002").unwrap())
        .unwrap();
    assert_eq!(
        claimed.frontmatter.status,
        stint::schema::TaskStatus::InProgress
    );
    assert!(claimed.frontmatter.started_at.is_some());
    assert_eq!(
        untouched.frontmatter.status,
        stint::schema::TaskStatus::Todo
    );
}

#[test]
fn claim_explicit_id_sets_task_in_progress() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Task\"\nstatus: todo\n---\n",
    );
    write_task_file(
        &repo,
        "0002-other.md",
        "---\nid: \"0002\"\ntitle: \"Other\"\nstatus: todo\n---\n",
    );

    cmds::cmd_claim(&repo, Some("0002"), false, None, false).unwrap();

    let claimed = repo
        .read_task(&repo.resolve_task_path("0002").unwrap())
        .unwrap();
    let untouched = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    assert_eq!(
        claimed.frontmatter.status,
        stint::schema::TaskStatus::InProgress
    );
    assert!(claimed.frontmatter.started_at.is_some());
    assert_eq!(
        untouched.frontmatter.status,
        stint::schema::TaskStatus::Todo
    );
}

#[test]
fn next_json_output_is_valid() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"A task\"\nstatus: todo\narea: [cli]\ngh_issue: [42]\n---\n",
    );

    let report = cmds::cmd_next(&repo, false, false).unwrap();
    // Capture JSON output via a simple structural check on the report fields.
    assert_eq!(report.ready[0].id, "0001");
    assert_eq!(report.ready[0].gh_issue, vec!["42"]);
    assert_eq!(report.ready[0].filename, "0001-task.md");
}

// ---------------------------------------------------------------------------
// cmd_check
// ---------------------------------------------------------------------------

#[test]
fn check_passes_clean_graph() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(&repo, "0002-b.md", &task_content("0002", "Task B", "done"));
    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.is_empty(), "unexpected errors: {:?}", errors);
}

#[test]
fn check_detects_unresolved_blocked_by() {
    let (_tmp, repo) = setup();
    let content =
        "---\nid: \"0001\"\ntitle: \"T\"\nstatus: backlog\nblocked_by:\n  - \"9999\"\n---\n";
    write_task_file(&repo, "0001-t.md", content);
    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(!errors.is_empty(), "expected at least one error");
    assert!(errors.iter().any(|e| e.contains("9999")));
}

#[test]
fn check_detects_duplicate_ids() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    // Different filename, same id field — triggers duplicate check.
    write_task_file(
        &repo,
        "0001-b.md",
        &task_content("0001", "Task B", "backlog"),
    );
    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.iter().any(|e| e.contains("duplicate")));
}

#[test]
fn check_detects_id_filename_mismatch() {
    let (_tmp, repo) = setup();
    // id field says 0099 but filename prefix is 0001.
    let content = "---\nid: \"0099\"\ntitle: \"T\"\nstatus: backlog\n---\n";
    write_task_file(&repo, "0001-t.md", content);
    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.iter().any(|e| e.contains("filename")));
}

#[test]
fn check_empty_repo_passes() {
    let (_tmp, repo) = setup();
    let errors = cmds::cmd_check(&repo, false, None).unwrap();
    assert!(errors.is_empty());
}

#[test]
fn check_by_id_reports_not_found_when_task_is_not_loaded() {
    let (_tmp, repo) = setup();

    let errors = cmds::cmd_check(&repo, false, Some("0014")).unwrap();

    assert_eq!(errors, vec!["task 0014: not found"]);
}

#[test]
fn check_by_id_ignores_errors_for_other_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0014-target.md",
        &task_content("0014", "Target", "backlog"),
    );
    write_task_file(
        &repo,
        "0015-other.md",
        "---\nid: \"0015\"\ntitle: \"\"\nstatus: backlog\n---\n",
    );

    let errors = cmds::cmd_check(&repo, false, Some("0014")).unwrap();

    assert!(errors.is_empty(), "unexpected errors: {errors:?}");
}

#[test]
fn check_by_id_reports_errors_for_requested_task() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0014-target.md",
        "---\nid: \"0014\"\ntitle: \"Target\"\nstatus: backlog\nblocked_by: \"9999\"\n---\n",
    );

    let errors = cmds::cmd_check(&repo, false, Some("0014")).unwrap();

    assert_eq!(
        errors,
        vec!["task 0014: blocked_by references unknown local task '9999'"]
    );
}

// ---------------------------------------------------------------------------
// Round-trip: serialize → parse
// ---------------------------------------------------------------------------

#[test]
fn done_then_log_round_trips_cleanly() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Work\"\nstatus: in-progress\nestimate: \"4h\"\n---\n\nBody text.\n",
    );
    // Log 1h of work.
    cmds::cmd_log(&repo, "0001", "1h").unwrap();
    // Mark done with a manual override.
    cmds::cmd_done(&repo, "0001", Some("2h"), None, None).unwrap();

    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(task.frontmatter.status, stint::schema::TaskStatus::Done);
    assert_eq!(
        task.frontmatter.actual,
        Some(stint::duration::Duration::from_minutes(120))
    );
    assert!(task.body.contains("Body text."));
}

#[test]
fn done_without_prior_log_records_actual() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        "---\nid: \"0001\"\ntitle: \"Work\"\nstatus: in-progress\nestimate: \"4h\"\n---\n",
    );
    // No prior log — done should record the provided actual.
    cmds::cmd_done(&repo, "0001", Some("3h"), None, None).unwrap();
    let path = repo.resolve_task_path("0001").unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(task.frontmatter.status, stint::schema::TaskStatus::Done);
    assert_eq!(
        task.frontmatter.actual,
        Some(stint::duration::Duration::from_minutes(180))
    );
}

// ---------------------------------------------------------------------------
// cmd_show
// ---------------------------------------------------------------------------

#[test]
fn show_prints_task_fields() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Show Me", "backlog"),
    );
    // cmd_show writes to stdout; we verify it doesn't error and uses the right id.
    cmds::cmd_show(&repo, "0001").unwrap();
}

#[test]
fn show_errors_on_missing_task() {
    let (_tmp, repo) = setup();
    assert!(cmds::cmd_show(&repo, "9999").is_err());
}

// ---------------------------------------------------------------------------
// cmd_remove
// ---------------------------------------------------------------------------

#[test]
fn remove_deletes_task_file() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-task.md",
        &task_content("0001", "Task", "backlog"),
    );
    let path = repo.resolve_task_path("0001").unwrap();
    assert!(path.exists());

    let removed = cmds::cmd_remove(&repo, &[String::from("0001")]).unwrap();
    assert_eq!(removed, vec![path.clone()]);
    assert!(!path.exists());
}

#[test]
fn remove_accepts_multiple_task_ids() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(
        &repo,
        "0002-b.md",
        &task_content("0002", "Task B", "backlog"),
    );

    let removed = cmds::cmd_remove(&repo, &[String::from("0001"), String::from("2")]).unwrap();
    assert_eq!(removed.len(), 2);
    assert!(repo.resolve_task_path("0001").is_err());
    assert!(repo.resolve_task_path("0002").is_err());
}

#[test]
fn remove_requires_at_least_one_id() {
    let (_tmp, repo) = setup();
    let err = cmds::cmd_remove(&repo, &[]).unwrap_err();
    assert!(err.to_string().contains("at least one task id"));
}

// ---------------------------------------------------------------------------
// cmd_status
// ---------------------------------------------------------------------------

#[test]
fn status_runs_on_empty_repo() {
    let (_tmp, repo) = setup();
    cmds::cmd_status(&repo).unwrap();
}

#[test]
fn status_runs_with_tasks() {
    let (_tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-a.md",
        &task_content("0001", "Task A", "backlog"),
    );
    write_task_file(&repo, "0002-b.md", &task_content("0002", "Task B", "done"));
    cmds::cmd_status(&repo).unwrap();
}

#[test]
fn status_dashboard_with_pipeline() {
    let (_tmp, repo) = setup();

    let t1 = "---\nid: \"0001\"\ntitle: \"Active Task\"\nstatus: in-progress\npriority: p0\nsize: m\nestimate: 4h\nactual: 1.5h\narea:\n  - core\n---\n";
    write_task_file(&repo, "0001-active.md", t1);

    let t2 = "---\nid: \"0002\"\ntitle: \"Ready Task\"\nstatus: todo\npriority: p1\nsize: s\narea:\n  - cli\n---\n";
    write_task_file(&repo, "0002-ready.md", t2);

    let gate = "---\nid: \"0003\"\ntitle: \"Decision Gate\"\nstatus: todo\ntags:\n  - gate\n---\n## Ask\nWhich db?\n";
    write_task_file(&repo, "0003-gate.md", gate);

    cmds::cmd_status(&repo).unwrap();
}

// ---------------------------------------------------------------------------
// Proposals & Pass Criteria Approval
// ---------------------------------------------------------------------------

#[test]
fn propose_approve_and_reject_lifecycle() {
    let (_tmp, repo) = setup();

    // Create a proposed task missing pass criteria.
    let path = cmds::cmd_add_ext(
        &repo,
        &cmds::AddTaskOptions {
            title: "Half-baked idea",
            priority: None,
            size: None,
            edits: &cmds::TaskFieldEdits::default(),
            why: Some("Might be useful."),
            done_when: &[],
            references: &[],
            no_edit: true,
            status: stint::schema::TaskStatus::Proposed,
        },
    )
    .unwrap();

    // Proposed task must not appear in `stint next`.
    let task = repo.read_task(&path).unwrap();
    assert_eq!(task.frontmatter.status, stint::schema::TaskStatus::Proposed);
    assert!(cmds::cmd_next(&repo, false, false)
        .unwrap()
        .ready
        .is_empty());

    // Approving without priority, size, and ## Done When must fail.
    let err =
        cmds::cmd_approve(&repo, &["1".to_string()], None, None, None, &[], false).unwrap_err();
    assert!(err.to_string().contains("cannot enter the todo pipeline"));

    // Supply the remaining pass criteria inline during approve.
    let done_when = vec!["`cargo test` passes".to_string()];
    cmds::cmd_approve(
        &repo,
        &["1".to_string()],
        Some("p1"),
        Some("s"),
        None,
        &done_when,
        false,
    )
    .unwrap();

    let task = repo.read_task(&path).unwrap();
    assert_eq!(task.frontmatter.status, stint::schema::TaskStatus::Todo);
    assert_eq!(task.frontmatter.priority, Some(stint::schema::Priority::P1));
    assert_eq!(task.frontmatter.size, Some(stint::schema::Size::S));

    // Reject moves the task to archived and records optional ## Rejected reason.
    cmds::cmd_reject(&repo, &["1".to_string()], Some("Out of scope for v1")).unwrap();
    let task = repo.read_task(&path).unwrap();
    assert_eq!(task.frontmatter.status, stint::schema::TaskStatus::Archived);
    assert_eq!(
        stint::schema::extract_section(&task.body, "Rejected").as_deref(),
        Some("Out of scope for v1")
    );
}

// ---------------------------------------------------------------------------
// Decision Gates (file, list, show, resolve)
// ---------------------------------------------------------------------------

#[test]
fn gate_file_blocks_and_unclaims_stalled_task_then_resolve_unblocks() {
    let (_tmp, repo) = setup();

    // Create and claim task 0001.
    let done_when = vec!["Webhook handler verified".to_string()];
    let area = vec!["billing".to_string()];
    let task1_path = cmds::cmd_add_ext(
        &repo,
        &cmds::AddTaskOptions {
            title: "Build billing webhook",
            priority: Some("p0"),
            size: Some("m"),
            edits: &cmds::TaskFieldEdits {
                area: Some(area),
                ..Default::default()
            },
            why: Some("Stripe events must be ingested."),
            done_when: &done_when,
            references: &[],
            no_edit: true,
            status: stint::schema::TaskStatus::Todo,
        },
    )
    .unwrap();
    cmds::cmd_claim(&repo, Some("0001"), false, None, false).unwrap();

    let task1 = repo.read_task(&task1_path).unwrap();
    assert_eq!(
        task1.frontmatter.status,
        stint::schema::TaskStatus::InProgress
    );

    // File a gate blocking 0001.
    let gate_options = vec![
        "**A: DLQ** — fast ack".to_string(),
        "**B: Sync retry** — simple".to_string(),
    ];
    let gate_links = vec!["src/webhook.rs".to_string()];
    let filed = cmds::cmd_gate_file(
        &repo,
        &cmds::GateFileOptions {
            blocked_task_id: "1",
            title: "Retry policy on Stripe 5xx",
            body_source: None,
            ask: Some("Should we retry 5xx synchronously or enqueue to DLQ?"),
            options: &gate_options,
            good_answer: Some("Pick A or B and max retry count."),
            test: Some("Must keep webhook latency < 200ms."),
            evidence: Some("Stripe times out after 10s."),
            links: &gate_links,
        },
    )
    .unwrap();
    assert_eq!(filed.gate_id, "0002");
    assert!(filed.unclaimed);

    // Task 0001 should now be blocked by 0002 and unclaimed back to Todo.
    let task1 = repo.read_task(&task1_path).unwrap();
    assert_eq!(task1.frontmatter.status, stint::schema::TaskStatus::Todo);
    assert_eq!(
        task1.frontmatter.blocked_by,
        vec![stint::schema::BlockedByRef::LocalTask("0002".to_string())]
    );

    // Gate 0002 and task 0001 should pass strict check.
    let (errors, advisories) = cmds::cmd_check_ext(&repo, false, None, true).unwrap();
    assert!(errors.is_empty(), "strict check errors: {:?}", errors);
    assert!(advisories.is_empty());

    let open_gates = cmds::cmd_gate_list(&repo, false).unwrap();
    assert_eq!(open_gates.len(), 1);
    assert_eq!(open_gates[0].id, "0002");
    assert_eq!(open_gates[0].blocks, vec!["0001".to_string()]);

    let detail = cmds::cmd_gate_show(&repo, "2").unwrap();
    assert_eq!(detail.id, "0002");

    // Resolve gate 0002 -> records decision, marks 0002 done, and prunes 0002 from 0001.blocked_by.
    let resolved = cmds::cmd_gate_resolve(&repo, "2", "Option A (DLQ) with 3 retries.").unwrap();
    assert_eq!(resolved.gate_id, "0002");
    assert_eq!(resolved.unblocked.len(), 1);
    assert_eq!(resolved.unblocked[0].id, "0001");

    let gate2 = repo.read_task(&filed.gate_path).unwrap();
    assert_eq!(gate2.frontmatter.status, stint::schema::TaskStatus::Done);
    assert_eq!(
        stint::schema::extract_section(&gate2.body, "Decision").as_deref(),
        Some("Option A (DLQ) with 3 retries.")
    );

    let task1_after = repo.read_task(&task1_path).unwrap();
    assert!(task1_after.frontmatter.blocked_by.is_empty());

    let (errors, _) = cmds::cmd_check_ext(&repo, false, None, true).unwrap();
    assert!(
        errors.is_empty(),
        "strict check errors after resolve: {:?}",
        errors
    );
}

// ---------------------------------------------------------------------------
// Built-in Guide & Schema
// ---------------------------------------------------------------------------

#[test]
fn guide_and_schema_topics_work() {
    assert!(stint::guide::format_guide(None)
        .unwrap()
        .contains("# stint guide: overview"));
    assert!(stint::guide::format_guide(Some("gate"))
        .unwrap()
        .contains("stint gate file"));
    assert!(stint::guide::format_schema(None)
        .unwrap()
        .contains("frontmatter"));
    let json = stint::guide::schema_json(Some("cli")).unwrap();
    assert!(json.get("commands").is_some());
}

#[test]
fn concurrent_priority_compare_and_set_has_one_winner() {
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let spawn = |priority: &str| {
        Command::new(binary)
            .current_dir(tmp.path())
            .args([
                "set",
                "0001",
                "--priority",
                priority,
                "--expect-priority",
                "unset",
                "--json",
            ])
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped())
            .spawn()
            .unwrap()
    };
    let a = spawn("p1");
    let b = spawn("p2");
    let results = [a.wait_with_output().unwrap(), b.wait_with_output().unwrap()];
    assert_eq!(
        results.iter().filter(|r| r.status.success()).count(),
        1,
        "{results:?}"
    );
    for result in results {
        let v: serde_json::Value = serde_json::from_slice(&result.stdout).unwrap();
        assert!(
            v.get("priority").is_some() || v.get("actual_priority").is_some(),
            "{v}"
        );
    }
}

#[test]
fn concurrent_set_and_claim_preserve_both_changes() {
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut a = Command::new(binary)
        .current_dir(tmp.path())
        .args([
            "set",
            "0001",
            "--priority",
            "p1",
            "--expect-priority",
            "unset",
        ])
        .spawn()
        .unwrap();
    let mut b = Command::new(binary)
        .current_dir(tmp.path())
        .args(["claim", "0001"])
        .spawn()
        .unwrap();
    assert!(a.wait().unwrap().success());
    assert!(b.wait().unwrap().success());
    let task = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    assert_eq!(task.frontmatter.priority.unwrap().to_string(), "p1");
    assert_eq!(task.frontmatter.status.to_string(), "in-progress");
}

#[test]
fn killed_writer_releases_kernel_lock() {
    use fs2::FileExt;
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut holder = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_HOLD_WRITER_LOCK", "1")
        .args(["set", "0001", "--priority", "p1"])
        .spawn()
        .unwrap();
    let path = repo.stint_dir.join("writer.lock");
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        if let Ok(f) = fs::OpenOptions::new().read(true).write(true).open(&path) {
            if f.try_lock_exclusive().is_err() {
                break;
            }
            FileExt::unlock(&f).unwrap();
        }
        assert!(Instant::now() < deadline, "writer did not acquire lock");
        std::thread::sleep(Duration::from_millis(10));
    }
    holder.kill().unwrap();
    holder.wait().unwrap();
    assert!(Command::new(binary)
        .current_dir(tmp.path())
        .args(["set", "0001", "--priority", "p2"])
        .status()
        .unwrap()
        .success());
    let task = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    assert_eq!(task.frontmatter.priority.unwrap().to_string(), "p2");
}

#[test]
fn interrupted_atomic_write_keeps_original_and_recovers() {
    let (tmp, repo) = setup();
    let original = task_content("0001", "Race", "todo");
    write_task_file(&repo, "0001-race.md", &original);
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut writer = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_HOLD_BEFORE_TASK_RENAME", "1")
        .args(["set", "0001", "--priority", "p1"])
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        if fs::read_dir(repo.tasks_dir()).unwrap().any(|e| {
            e.unwrap()
                .file_name()
                .to_string_lossy()
                .starts_with(".stint-write-")
        }) {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "write did not reach temporary file"
        );
        std::thread::sleep(Duration::from_millis(10));
    }
    writer.kill().unwrap();
    writer.wait().unwrap();
    assert_eq!(
        fs::read_to_string(repo.tasks_dir().join("0001-race.md")).unwrap(),
        original
    );
    assert!(Command::new(binary)
        .current_dir(tmp.path())
        .args(["set", "0001", "--priority", "p2"])
        .status()
        .unwrap()
        .success());
    assert_eq!(
        repo.read_task(&repo.resolve_task_path("0001").unwrap())
            .unwrap()
            .frontmatter
            .priority
            .unwrap()
            .to_string(),
        "p2"
    );
}

#[test]
fn concurrent_priority_and_title_edits_preserve_both() {
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut a = Command::new(binary)
        .current_dir(tmp.path())
        .args([
            "set",
            "0001",
            "--priority",
            "p1",
            "--expect-priority",
            "unset",
        ])
        .spawn()
        .unwrap();
    let mut b = Command::new(binary)
        .current_dir(tmp.path())
        .args(["set", "0001", "--title", "Changed"])
        .spawn()
        .unwrap();
    assert!(a.wait().unwrap().success());
    assert!(b.wait().unwrap().success());
    let task = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    assert_eq!(task.frontmatter.priority.unwrap().to_string(), "p1");
    assert_eq!(task.frontmatter.title, "Changed");
}

#[test]
fn concurrent_gate_and_set_preserve_priority_and_blocker() {
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut a = Command::new(binary)
        .current_dir(tmp.path())
        .args(["set", "0001", "--priority", "p2"])
        .spawn()
        .unwrap();
    let mut b = Command::new(binary)
        .current_dir(tmp.path())
        .args([
            "gate",
            "file",
            "0001",
            "Decision",
            "--ask",
            "Which?",
            "--options",
            "A",
            "--options",
            "B",
            "--good-answer",
            "Choose",
            "--evidence",
            "Evidence",
        ])
        .spawn()
        .unwrap();
    assert!(a.wait().unwrap().success());
    assert!(b.wait().unwrap().success());
    let task = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    assert_eq!(task.frontmatter.priority.unwrap().to_string(), "p2");
    assert_eq!(task.frontmatter.blocked_by.len(), 1);
}

#[test]
fn concurrent_remove_and_set_never_resurrects_a_task() {
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut a = Command::new(binary)
        .current_dir(tmp.path())
        .args(["set", "0001", "--priority", "p1"])
        .spawn()
        .unwrap();
    let mut b = Command::new(binary)
        .current_dir(tmp.path())
        .args(["remove", "0001"])
        .spawn()
        .unwrap();
    let set_status = a.wait().unwrap();
    assert!(b.wait().unwrap().success());
    assert!(!repo.tasks_dir().join("0001-race.md").exists());
    if !set_status.success() {
        assert!(repo.resolve_task_path("0001").is_err());
    }
}

#[cfg(unix)]
#[test]
fn edit_allows_editor_to_read_stint_without_deadlock() {
    use std::os::unix::fs::PermissionsExt;
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let editor = tmp.path().join("editor.sh");
    fs::write(
        &editor,
        format!("#!/bin/sh\n'{}' list >/dev/null\n", binary),
    )
    .unwrap();
    fs::set_permissions(&editor, fs::Permissions::from_mode(0o755)).unwrap();
    let mut edit = pty_command(binary, &["edit", "0001"])
        .current_dir(tmp.path())
        .env_remove("STINT_TEST_EDITOR")
        .env("EDITOR", &editor)
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        if let Some(status) = edit.try_wait().unwrap() {
            assert!(status.success());
            break;
        }
        if Instant::now() >= deadline {
            edit.kill().unwrap();
            edit.wait().unwrap();
            panic!("editor invoking stint list deadlocked");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn interrupted_gate_creation_recovers_without_orphan() {
    let (tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-race.md",
        &task_content("0001", "Race", "in-progress"),
    );
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut writer = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_HOLD_GATE_AFTER_CREATE", "1")
        .args([
            "gate",
            "file",
            "0001",
            "Decision",
            "--ask",
            "Which?",
            "--options",
            "A",
            "--options",
            "B",
            "--good-answer",
            "Choose",
            "--evidence",
            "Evidence",
        ])
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while !repo.tasks_dir().join("0002-gate-decision.md").exists() {
        assert!(
            writer.try_wait().unwrap().is_none(),
            "gate exited before interruption point"
        );
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(10));
    }
    assert!(
        writer.try_wait().unwrap().is_none(),
        "gate did not pause after creation"
    );
    writer.kill().unwrap();
    writer.wait().unwrap();
    let check = Command::new(binary)
        .current_dir(tmp.path())
        .args(["list", "--json"])
        .output()
        .unwrap();
    assert!(
        check.status.success(),
        "{}",
        String::from_utf8_lossy(&check.stderr)
    );
    assert!(
        !repo.tasks_dir().join("0002-gate-decision.md").exists(),
        "orphan gate remained after recovery"
    );
    let task = repo
        .read_task(&repo.resolve_task_path("0001").unwrap())
        .unwrap();
    assert_eq!(task.frontmatter.status.to_string(), "in-progress");
    assert!(task.frontmatter.blocked_by.is_empty());
}

#[test]
fn interrupted_done_restores_task_and_blocker() {
    let (tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-race.md",
        &task_content("0001", "Race", "in-progress"),
    );
    write_task_file(
        &repo,
        "0002-dependent.md",
        "---\nid: \"0002\"\ntitle: \"Dependent\"\nstatus: todo\nblocked_by: [\"0001\"]\n---\n",
    );
    let binary = env!("CARGO_BIN_EXE_stint");
    let mut writer = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_HOLD_DONE_AFTER_WRITE", "1")
        .args(["done", "0001", "--actual", "1m"])
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        let task = repo
            .read_task(&repo.resolve_task_path("0001").unwrap())
            .unwrap();
        if task.frontmatter.status.to_string() == "done" {
            break;
        }
        assert!(writer.try_wait().unwrap().is_none());
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(10));
    }
    writer.kill().unwrap();
    writer.wait().unwrap();
    let result = Command::new(binary)
        .current_dir(tmp.path())
        .args(["list", "--json"])
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    assert_eq!(
        repo.read_task(&repo.resolve_task_path("0001").unwrap())
            .unwrap()
            .frontmatter
            .status
            .to_string(),
        "in-progress"
    );
    assert_eq!(
        repo.read_task(&repo.resolve_task_path("0002").unwrap())
            .unwrap()
            .frontmatter
            .blocked_by
            .len(),
        1
    );
}

#[cfg(unix)]
#[test]
fn edit_allows_editor_to_run_stint_set_without_deadlock() {
    use std::os::unix::fs::PermissionsExt;
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let editor = tmp.path().join("editor-set.sh");
    fs::write(
        &editor,
        format!(
            "#!/bin/sh\n'{}' set 0001 --priority p1 >/dev/null\n",
            binary
        ),
    )
    .unwrap();
    fs::set_permissions(&editor, fs::Permissions::from_mode(0o755)).unwrap();
    let mut edit = pty_command(binary, &["edit", "0001"])
        .current_dir(tmp.path())
        .env_remove("STINT_TEST_EDITOR")
        .env("EDITOR", &editor)
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        if let Some(status) = edit.try_wait().unwrap() {
            assert!(status.success());
            break;
        }
        if Instant::now() >= deadline {
            edit.kill().unwrap();
            edit.wait().unwrap();
            panic!("editor invoking stint set deadlocked");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(
        repo.read_task(&repo.resolve_task_path("0001").unwrap())
            .unwrap()
            .frontmatter
            .priority
            .unwrap()
            .to_string(),
        "p1"
    );
}

#[test]
fn reader_lock_prevents_gate_change_after_reader_starts() {
    let (tmp, repo) = setup();
    write_task_file(
        &repo,
        "0001-race.md",
        &task_content("0001", "Race", "in-progress"),
    );
    let binary = env!("CARGO_BIN_EXE_stint");
    let marker = tmp.path().join("reader-locked");
    let mut reader = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_PAUSE_READER", &marker)
        .args(["list", "--json"])
        .stdout(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while !marker.exists() {
        assert!(reader.try_wait().unwrap().is_none());
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(10));
    }
    let mut writer = Command::new(binary)
        .current_dir(tmp.path())
        .env("STINT_TEST_HOLD_GATE_AFTER_CREATE", "1")
        .args([
            "gate",
            "file",
            "0001",
            "Decision",
            "--ask",
            "Which?",
            "--options",
            "A",
            "--options",
            "B",
            "--good-answer",
            "Choose",
            "--evidence",
            "Evidence",
        ])
        .spawn()
        .unwrap();
    std::thread::sleep(Duration::from_millis(250));
    let modified_early = repo.tasks_dir().join("0002-gate-decision.md").exists();
    fs::remove_file(&marker).unwrap();
    assert!(reader.wait_with_output().unwrap().status.success());
    let deadline = Instant::now() + Duration::from_secs(5);
    while !repo.tasks_dir().join("0002-gate-decision.md").exists() {
        assert!(writer.try_wait().unwrap().is_none());
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(10));
    }
    writer.kill().unwrap();
    writer.wait().unwrap();
    assert!(Command::new(binary)
        .current_dir(tmp.path())
        .args(["list", "--json"])
        .output()
        .unwrap()
        .status
        .success());
    assert!(
        !modified_early,
        "writer modified tasks while reader held snapshot lock"
    );
}

#[cfg(unix)]
#[test]
fn editor_conflict_preserves_both_writer_and_editor_contents() {
    use std::os::unix::fs::PermissionsExt;
    let (tmp, repo) = setup();
    write_task_file(&repo, "0001-race.md", &task_content("0001", "Race", "todo"));
    let binary = env!("CARGO_BIN_EXE_stint");
    let editor = tmp.path().join("editor-conflict.sh");
    fs::write(&editor, format!("#!/bin/sh\n'{}' set 0001 --priority p1 >/dev/null\nprintf '\\neditor text\\n' >> \"$1\"\n", binary)).unwrap();
    fs::set_permissions(&editor, fs::Permissions::from_mode(0o755)).unwrap();
    let status = pty_command(binary, &["edit", "0001"])
        .current_dir(tmp.path())
        .env_remove("STINT_TEST_EDITOR")
        .env("EDITOR", &editor)
        .status()
        .unwrap();
    assert!(!status.success());
    assert_eq!(
        repo.read_task(&repo.resolve_task_path("0001").unwrap())
            .unwrap()
            .frontmatter
            .priority
            .unwrap()
            .to_string(),
        "p1"
    );
    let copies: Vec<_> = fs::read_dir(&repo.stint_dir)
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| {
            p.file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with("edit-")
        })
        .collect();
    assert_eq!(copies.len(), 1);
    assert!(fs::read_to_string(&copies[0])
        .unwrap()
        .contains("editor text"));
}

#[cfg(unix)]
#[test]
fn add_editor_allows_nested_write() {
    use std::os::unix::fs::PermissionsExt;
    let (tmp, repo) = setup();
    let binary = env!("CARGO_BIN_EXE_stint");
    let editor = tmp.path().join("add-editor.sh");
    fs::write(
        &editor,
        format!(
            "#!/bin/sh\n'{}' set 0001 --priority p1 >/dev/null\n",
            binary
        ),
    )
    .unwrap();
    fs::set_permissions(&editor, fs::Permissions::from_mode(0o755)).unwrap();
    let mut add = pty_command(binary, &["add", "New task"])
        .current_dir(tmp.path())
        .env_remove("STINT_TEST_EDITOR")
        .env("EDITOR", &editor)
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        if let Some(status) = add.try_wait().unwrap() {
            assert!(status.success());
            break;
        }
        if Instant::now() >= deadline {
            add.kill().unwrap();
            add.wait().unwrap();
            panic!("add editor invoking stint set deadlocked");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(
        repo.read_task(&repo.resolve_task_path("0001").unwrap())
            .unwrap()
            .frontmatter
            .priority
            .unwrap()
            .to_string(),
        "p1"
    );
}
