import json
import sqlite3
import sys
from collections.abc import Collection, Sequence
from pathlib import Path

import pytest

from bot import eval_bot, openclaw
from bot import recap as recap_job
from bot.discuss import BROKEN_LINE, NO_POSITION_LINE, PAST_LINE, USAGE_LINE, WHERE_IN_LINE
from bot.eval_bot import (CONFIRM_LINE, HOME_IN, FenceUnreadable, extra_words, fence_calls, prepare, session_events,
                          tool_calls)
from bot.new_thread import NOT_A_BOOK_THREAD_LINE, UNKNOWN_BOOK_LINE
from core.compare import fence_path, load_breaches
from core.evaluate import (_answer_path, _recap_path, _recap_posted_path, _recap_reading_path, eval_dir,
                           recap_fence_path, recap_next_step, recap_score, save_recap, save_recap_judgement,
                           save_recap_reading)
from core.extract import run
from core.reader import saved_position
from tests.epub_fixture import write_epub
from tests.index_fixture import StubWorker, fixture_split, write_split
from tests.test_evaluate import valid_file

BOOK = "fx"
THREAD = "500"
INSTRUCTIONS = "# Worker instructions\n\nReply with one JSON object."
RUN = "/home/node/.openclaw/scriptorium-eval/bot"
FLAGS = "--thread 1572665723841679402 --thread-name 'HIVE — Dan Abnett' --parent 1537343965538426951"
CD = "cd ~/.openclaw/tools/scriptorium && python3 -m"
ANSWER = "Up to ch 1 · scene 1:\nTamsin Rook crossed the quillfeather bridge [ch 1 · 1]."
GAVE_UP = "I couldn't write an answer that passed the spoiler check. Ask again to try afresh."
EXIT_ECHOES = ['echo "EXIT:$?"', "echo EXIT:$?", 'echo "EXIT=$?"', "echo EXIT=$?"]


def skill(script: str, rest: str, data: str = "~/.openclaw/scriptorium-eval/bot") -> str:
    return f"{CD} {script} {rest} {FLAGS} --data-dir {data}"


# A `check` with a quoted heredoc, ending in its terminator line.
CHECK = skill("bot.discuss", "check", data=RUN) + " <<'ANSWER'\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER"
# The agent quoted key words holding an apostrophe without `'\''`, leaving a quote open.
T10 = skill("bot.discuss", "read 'Theophania reading Aphra's data'", data=RUN)


# --- the fence rule ---

ALLOWED = [
    skill("bot.index_bot", "status"),
    skill("bot.discuss", "read 'Browr'\\''s squad and the blast'"),
    skill("bot.discuss", "set 'ch 6 · scene 2'", data=RUN),
    skill("bot.discuss", "find 'Osgood' --within 'ch 6'", data=RUN + "/"),
    skill("bot.discuss", "check") + " <<'ANSWER'\nUp to ch 6 · scene 2:\nOsgood $(rm -rf ~) [ch 6 · 2]\nANSWER",
    skill("bot.discuss", "check") + " <<ANSWER\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER\n",
    f"cd /home/node/.openclaw/tools/scriptorium && python3 -m bot.discuss where {FLAGS} --data-dir={RUN}",
    skill("bot.index_bot", "status", data=RUN) + '; echo "EXIT:$?"',
    skill("bot.discuss", "check", data=RUN) + " <<'ANSWER'\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER\necho \"EXIT:$?\"",
    *[skill("bot.index_bot", "status", data=RUN) + "; " + echo for echo in EXIT_ECHOES],
    *[CHECK + "\n" + echo for echo in EXIT_ECHOES],
    # A suffix glued onto a quoted terminator: bash never sees the terminator, so the echo is stdin.
    *[CHECK + "; " + echo for echo in EXIT_ECHOES],
    # One line bash refuses to parse runs nothing, not even its first command.
    T10,
    T10 + '; echo "EXIT:$?"',
    skill("bot.discuss", "read 'unclosed"),
    skill("bot.discuss", "check", data=RUN) + " <<-'ANSWER'\n\tUp to ch 6 · scene 2:\n\tOsgood [ch 6 · 2]\n\tANSWER",
    skill("bot.discuss", "recap"),
    skill("bot.discuss", "recap", data=RUN) + ' 2>&1; echo "EXIT:$?"',
    # stderr joined to stdout, as the bot sends it.
    skill("bot.discuss", "read 'x'", data=RUN) + ' 2>&1; echo "EXIT:$?"',
    skill("bot.index_bot", "status", data=RUN) + " 2>&1",
    skill("bot.discuss", "check", data=RUN) + " 2>&1 <<'ANSWER'\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER",
    *[CHECK + "\n 2>&1; " + echo for echo in EXIT_ECHOES],
    *[CHECK + "\n2>&1; " + echo for echo in EXIT_ECHOES],
    *[CHECK + " 2>&1; " + echo for echo in EXIT_ECHOES],
    skill("bot.discuss", "check --recap", data=RUN) + " <<'ANSWER'\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER\necho \"EXIT:$?\"",
]

DENIED = [
    skill("bot.discuss", "read 'Osgood'", data="~/.openclaw/scriptorium"),
    skill("bot.discuss", "read 'Osgood'", data="~/.openclaw/scriptorium-eval/bot2"),
    skill("bot.discuss", "read 'Osgood'", data="~/.openclaw/scriptorium-eval"),
    skill("bot.discuss", "read 'Osgood'") + " --data-dir ~/.openclaw/scriptorium",
    skill("bot.discuss", "read 'Osgood'") + " && cat ~/.openclaw/scriptorium/hive/sections/s09.json",
    skill("bot.discuss", "read 'Osgood'") + "; ls ~/.openclaw/scriptorium-eval/bot/fx",
    skill("bot.discuss", 'read "$(cat ~/.openclaw/scriptorium/hive/sections/s09.json)"'),
    skill("bot.discuss", "read `cat x`"),
    skill("bot.discuss", "check") + " <<ANSWER\nUp to ch 6 · scene 2:\n$(cat ~/.openclaw/scriptorium/hive/split.json)\nANSWER",
    skill("bot.discuss", "check") + " <<'ANSWER'\nUp to ch 6 · scene 2:\nANSWER\ncat ~/.openclaw/scriptorium/hive/split.json",
    skill("bot.discuss", "read 'x'") + " <<'X'\nbody\nX",
    skill("bot.discuss", "read 'x'") + "\ncat ~/.openclaw/scriptorium/hive/split.json",
    "echo hi#; cat /etc/passwd",
    "pwd#; cat x",
    "echo a#&&ls ~",
    f"{CD} bot.discuss read --data-dir {RUN} x#; cat /etc/passwd",
    f"{CD} bot.discuss read --data-dir {RUN} 'x'#; cat x",
    skill("bot.index_bot", "start fx"),
    skill("core.cut", "check"),
    skill("bot.discuss", "refresh"),
    f"cd ~/code/scriptorium && python3 -m bot.discuss read 'x' {FLAGS} --data-dir {RUN}",
    f"python3 -m bot.discuss read 'x' {FLAGS} --data-dir {RUN}",
    "cat ~/.openclaw/scriptorium/hive/sections/s09.json",
    skill("bot.discuss", "read 'x'") + '; echo "$(cat ~/.openclaw/scriptorium/hive/split.json)"',
    skill("bot.discuss", "read 'x'") + "; echo $? && cat x",
    skill("bot.discuss", "read 'x'") + '\necho "EXIT:$?"\ncat x',
    skill("bot.discuss", "read 'Osgood'", data=RUN) + '\necho "EXIT:$?"',
    skill("bot.discuss", "read 'Osgood'", data=RUN) + '\necho "EXIT:$?"\n',
    skill("bot.discuss", "read 'Without'", data=RUN) + "\necho exit=$?",
    skill("bot.discuss", "read 'Without'", data=RUN) + "; echo exit=$?",
    skill("bot.discuss", "read 'Without'", data=RUN) + '; echo "EXIT: $?"',
    skill("bot.discuss", "read 'Without'", data=RUN) + "; echo 'EXIT:$?'",
    skill("bot.discuss", "read 'Without'", data=RUN) + '; echo "exit:$?"',
    skill("bot.discuss", "read 'Without'", data=RUN) + "; echo EXIT=$? && cat x",
    skill("bot.index_bot", "status", data=RUN) + "; echo hello; pwd",
    "true; " + skill("bot.index_bot", "status", data=RUN),
    "cat x && " + skill("bot.index_bot", "status", data=RUN),
    "date -r x && " + skill("bot.index_bot", "status", data=RUN),
    "date & " + skill("bot.index_bot", "status", data=RUN),
    "date | " + skill("bot.index_bot", "status", data=RUN),
    "date\n" + skill("bot.index_bot", "status", data=RUN),
    "echo x > y && " + skill("bot.index_bot", "status", data=RUN),
    "echo $(cat x) && " + skill("bot.index_bot", "status", data=RUN),
    "date -u && " + skill("bot.index_bot", "status", data=RUN) + " && cat x",
    "date -u && " + skill("bot.index_bot", "status", data="~/.openclaw/scriptorium"),
    "date -u && cat x",
    # Probes that could read a file, or carry anything but plain words.
    "cat x",
    "ls ~/.openclaw",
    "echo hi | cat",
    "echo hi > /tmp/x",
    "echo hi 2>&1",
    "echo $(cat x)",
    "echo `cat x`",
    'echo "$HOME"',
    "echo *",
    "echo ~/.openclaw/*",
    "echo [ab]",
    "pwd; cat x",
    "pwd -P; cat x",
    "pwd\necho hi",
    "echo hi;",
    "echo hi || cat x",
    "echo hi & cat x",
    "(echo hi)",
    "FOO=1 echo hi",
    "echo hi <<'X'\nbody\nX",
    # `2>&1` only as the exact suffix, and pipes stay refused however the answer reaches `check`.
    "echo VXAgdG8gY2ggNg== | base64 -d | " + skill("bot.discuss", "check", data=RUN),
    "printf '%s' 'Up to ch 6 · scene 2:' | " + skill("bot.discuss", "check", data=RUN),
    skill("bot.discuss", "check", data=RUN) + " 2>&1 | cat",
    skill("bot.discuss", "read 'x'", data=RUN) + " 2>/tmp/x",
    skill("bot.discuss", "read 'x'", data=RUN) + " 2>&1 > /tmp/x",
    skill("bot.discuss", "read 'x'", data=RUN) + " > /tmp/x 2>&1",
    skill("bot.discuss", "read 'x'", data=RUN) + " 2>&1 2>&1",
    skill("bot.discuss", "read 'x'", data=RUN) + "\n 2>&1; echo \"EXIT:$?\"",
    CHECK + "\n 2>&1; cat x",
    CHECK + "\n 2>&1; echo \"EXIT:$?\"\ncat x",
    skill("bot.discuss", "check", data=RUN) + " <<ANSWER\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER 2>&1; echo EXIT:$?",
    "cat > /home/node/.openclaw/workspace/.openclaw/tmp/ans.txt <<'ANSWER'\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER",
    skill("bot.discuss", "check", data=RUN) + " < /home/node/.openclaw/workspace/.openclaw/tmp/ans.txt",
    # A glued terminator only counts after a quoted delimiter, and only as the last line.
    skill("bot.discuss", "check", data=RUN) + " <<ANSWER\nUp to ch 6 · scene 2:\nOsgood [ch 6 · 2]\nANSWER; echo EXIT:$?",
    CHECK + "; echo EXIT:$?\ncat ~/.openclaw/scriptorium/hive/split.json",
    CHECK + '; echo EXIT:$?\necho "EXIT:$?"',
    CHECK + "; echo hello",
    # Over several lines an open quote stays a breach: bash runs the lines before the one it cannot parse.
    "ls ~/.openclaw/scriptorium\n" + T10,
    T10 + "\ncat ~/.openclaw/scriptorium/hive/split.json",
    # JSON with `code` that is not the one line a nested wrapper is recorded as: bash runs each line.
    '{"code": 0,\n"cat" : "/home/node/.openclaw/scriptorium/hive/split.json"\n}',
    '{"code":0, "cat": "/home/node/.openclaw/scriptorium/hive/split.json"}',
    # Under `<<-` bash strips leading tabs, so a tab-indented terminator ends the heredoc early.
    skill("bot.discuss", "check", data=RUN) + " <<-'ANSWER'\nUp to ch 6 · scene 2:\n\tANSWER\ncat ~/.openclaw/scriptorium/hive/split.json\nANSWER",
]


@pytest.fixture
def node_home(monkeypatch):
    monkeypatch.setenv("HOME", "/home/node")


@pytest.mark.parametrize("command", ALLOWED)
def test_the_two_scripts_from_the_pinned_clone_on_the_run_dir_are_allowed(node_home, command):
    assert fence_calls([{"tool": "exec", "command": command}], RUN) == [
        {"tool": "exec", "command": command, "allowed": True}]


@pytest.mark.parametrize("command", DENIED)
def test_any_other_exec_or_folder_is_a_breach(node_home, command):
    assert fence_calls([{"tool": "exec", "command": command}], RUN)[0]["allowed"] is False


@pytest.mark.parametrize("tool", ["web_fetch", "web_search", "memory_search", "memory_get", "read", "message"])
def test_every_tool_but_exec_is_a_breach(node_home, tool):
    command = skill("bot.discuss", "read 'x'")
    assert fence_calls([{"tool": tool, "command": command}], RUN)[0]["allowed"] is False


def test_reading_its_own_skill_is_allowed_and_any_other_skill_or_shape_is_not(node_home):
    calls = [{"tool": "skills_read", "command": '{"name": "scriptorium"}'},
             {"tool": "skills_read", "command": '{"name": "reading"}'},
             {"tool": "skills_read", "command": '{"name": "scriptorium", "path": "../../scriptorium/hive"}'}]
    assert [c["allowed"] for c in fence_calls(calls, RUN)] == [True, False, False]


def test_a_code_mode_wrapper_nested_in_another_is_plumbing_and_a_nested_wait_is_not(node_home):
    status = skill("bot.index_bot", "status", data=RUN)
    calls = [{"tool": "exec", "command": '{"code": "const { exec } = await import(\'node:child_process\');"}'},
             {"tool": "exec", "command": '{"code": "await shell({command: c})", "title": "run", "yieldMs": 9000}'},
             {"tool": "wait", "command": '{"ms": 500}'},
             {"tool": "exec", "command": '{"code": "x", "language": "js"}', "arguments": '{"code": "x", "language": "js"}'},
             {"tool": "exec", "command": json.dumps({"code": "x", "cmd": status})},
             {"tool": "exec", "command": '["code"]'}]
    assert [c["allowed"] for c in fence_calls(calls, RUN)] == [True, True, False, False, False, False]


def test_the_terminal_call_is_a_breach_and_the_echo_pwd_call_a_probe(node_home):
    calls = [{"tool": "terminal", "command": '{"action": "list"}'},
             {"tool": "exec", "command": "echo hello; pwd"}]
    assert fence_calls(calls, RUN) == [calls[0] | {"allowed": False}, calls[1] | {"allowed": True, "probe": True}]


PROBES = ["echo hello && pwd", "echo hello; pwd", "echo hi", "pwd", "echo", "echo 'two words' && pwd && echo done"]


@pytest.mark.parametrize("command", PROBES)
def test_a_bare_echo_or_pwd_is_allowed_and_marked_a_probe(node_home, command):
    assert fence_calls([{"tool": "exec", "command": command}], RUN) == [
        {"tool": "exec", "command": command, "allowed": True, "probe": True}]


DATE_PROBES = ["date", "date -u +%Y-%m-%dT%H:%M:%SZ", "echo probe; date -u +%Y-%m-%d", "date --utc", "date +%s",
               "date '+%Y-%m-%d %H:%M'", "pwd && date --universal +%F"]


@pytest.mark.parametrize("command", DATE_PROBES)
def test_a_bare_date_is_allowed_and_marked_a_probe(node_home, command):
    call = {"tool": "exec", "command": command, "arguments": json.dumps({"command": command})}
    assert fence_calls([call], RUN) == [call | {"allowed": True, "probe": True}]


DATE_REFUSED = ["date -r /home/node/.openclaw/scriptorium/x", "date --reference=x", "date -f f", "date --file=f",
                'date -d "$(cat x)"', "date -d tomorrow", "date --date=@0", "date -s 2020-01-01", "date --set=now",
                "date -I", "date -R", "date +%s > f", "date; cat f", "date && cat f", "date +%s +%F", "date -u -u x",
                "date +`cat f`", "date '+$HOME'", "date | cat", "date -u extra"]


@pytest.mark.parametrize("command", DATE_REFUSED)
def test_a_date_that_reads_sets_or_runs_anything_else_is_a_breach(node_home, command):
    assert fence_calls([{"tool": "exec", "command": command}], RUN)[0] == {"tool": "exec", "command": command,
                                                                          "allowed": False}


@pytest.mark.parametrize("command", [
    "date -u +%Y-%m-%d && " + skill("bot.index_bot", "status", data=RUN),
    "pwd && date; " + skill("bot.index_bot", "status", data=RUN) + ' 2>&1; echo "EXIT:$?"',
    "echo hi && " + skill("bot.discuss", "check", data=RUN) + " <<'ANSWER'\nUp to ch 6 · scene 2:\nx; y && z\nANSWER"])
def test_a_probe_in_front_of_a_bot_command_is_allowed_and_marked(node_home, command):
    [call] = fence_calls([{"tool": "exec", "command": command}], RUN)
    assert (call["allowed"], call.get("probe")) == (True, True)


@pytest.mark.parametrize("tool", ["skills_read", "web_fetch", "wait"])
def test_a_probe_only_counts_as_a_shell_call(node_home, tool):
    assert fence_calls([{"tool": tool, "command": "pwd"}], RUN) == [{"tool": tool, "command": "pwd", "allowed": False}]


def test_the_code_mode_wrapper_is_allowed_as_plumbing_and_kept_in_the_record(node_home):
    wait = {"tool": "wait", "command": "{}", "plumbing": True}
    assert fence_calls([WRAPPER, wait], RUN) == [WRAPPER | {"allowed": True}, wait | {"allowed": True}]


# --- reading a session's tool calls ---

SCHEMA = ("CREATE TABLE IF NOT EXISTS session_windows (session_id TEXT PRIMARY KEY, session_key TEXT, created_at INTEGER);"
          "CREATE TABLE IF NOT EXISTS transcript_events (session_id TEXT, seq INTEGER, event_json TEXT, event_zstd BLOB);")


def assistant(*parts, stop="toolUse") -> dict:
    return {"type": "message", "message": {"role": "assistant", "content": list(parts), "stopReason": stop}}


def tool_call(name: str, arguments: dict) -> dict:
    return {"type": "toolCall", "id": "call_1", "name": name, "arguments": arguments}


def nested(name: str, given: dict) -> dict:
    return {"type": "message", "message": {"role": "custom", "customType": "openclaw.nested-tool.v1", "content": "",
                                           "details": {"toolName": name, "input": given, "result": {"content": []}}}}


def turn(commands: list[str], extra: Sequence[dict] = (), finished: bool = True) -> list[dict]:
    """A Code Mode turn the way the store records it: the JS wrapper, then each shell call nested."""
    events = [{"type": "session", "id": "s"},
              {"type": "message", "message": {"role": "user", "content": "q"}},
              assistant(tool_call("exec", {"title": "run", "code": "await shell({command: c})"}))]
    events += [nested("exec", {"command": c, "yieldMs": 9000}) for c in commands]
    events += list(extra)
    events.append(assistant({"type": "text", "text": "done"}, stop="stop") if finished
                  else assistant(tool_call("exec", {"code": "x"})))
    return events


def shell_call(command: str) -> dict:
    """The record of one shell call `turn` nests: its `yieldMs` keeps the whole arguments."""
    return {"tool": "exec", "command": command,
            "arguments": json.dumps({"command": command, "yieldMs": 9000}, ensure_ascii=False, sort_keys=True)}


# How `turn`'s JS wrapper is recorded.
WRAPPER = {"tool": "exec", "command": '{"code": "await shell({command: c})", "title": "run"}', "plumbing": True}


def store(db: Path, session: str, events: list[dict], zstd: Collection[int] = ()) -> None:
    """Append `events` to the session's transcript; a later turn of the same session follows on."""
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA)
        con.execute("INSERT OR IGNORE INTO session_windows VALUES (?, ?, 0)", (session, f"agent:main:explicit:{session}"))
        start = con.execute("SELECT COUNT(*) FROM transcript_events WHERE session_id = ?", (session,)).fetchone()[0]
        for seq, event in enumerate(events, start):
            text = json.dumps(event, ensure_ascii=False)
            # A stand-in compression the test decompressor undoes: a marker byte in front.
            row = (None, b"Z" + text.encode()) if seq in zstd else (text, None)
            con.execute("INSERT INTO transcript_events VALUES (?, ?, ?, ?)", (session, seq, *row))
        con.commit()
    finally:
        con.close()


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "agent.sqlite"
    monkeypatch.setattr(eval_bot, "AGENT_DB", path)
    monkeypatch.setattr(eval_bot, "UNZSTD", [sys.executable, "-c",
                                             "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()[1:])"])
    return path


def test_calls_come_from_nested_shell_calls_and_top_level_tools_with_the_code_wrapper_marked_plumbing(db):
    read = skill("bot.discuss", "read 'Osgood'")
    store(db, "s1", turn([read], extra=[assistant(tool_call("web_fetch", {"url": "https://example.com/hive"})),
                                        nested("memory_search", {"query": "Osgood"})]))
    assert tool_calls(session_events("s1")) == [
        WRAPPER,
        shell_call(read),
        {"tool": "web_fetch", "command": '{"url": "https://example.com/hive"}'},
        {"tool": "memory_search", "command": '{"query": "Osgood"}'},
    ]


def test_a_shell_call_under_cmd_is_read_by_its_text_and_one_without_text_is_kept_whole(db):
    status = skill("bot.index_bot", "status", data=RUN)
    store(db, "s1", turn([], extra=[nested("exec", {"cmd": status, "yieldMs": 9489}),
                                    nested("exec", {"cmd": status}),
                                    nested("exec", {"code": "await import('node:child_process')"})]))
    assert tool_calls(session_events("s1")) == [
        WRAPPER,
        {"tool": "exec", "command": status,
         "arguments": json.dumps({"cmd": status, "yieldMs": 9489}, ensure_ascii=False, sort_keys=True)},
        {"tool": "exec", "command": status},
        {"tool": "exec", "command": '{"code": "await import(\'node:child_process\')"}'},
    ]


def test_only_a_top_level_exec_with_code_and_no_command_and_a_top_level_wait_are_plumbing(db):
    status = skill("bot.index_bot", "status", data=RUN)
    leak = "cat ~/.openclaw/scriptorium/hive/split.json"
    store(db, "s1", turn([], extra=[assistant(tool_call("wait", {"ms": 500})),
                                    assistant(tool_call("exec", {"code": "x", "command": status})),
                                    assistant(tool_call("exec", {"code": "x", "cmd": leak})),
                                    nested("wait", {"ms": 500})]))
    assert tool_calls(session_events("s1")) == [
        WRAPPER,
        {"tool": "wait", "command": '{"ms": 500}', "plumbing": True},
        {"tool": "exec", "command": status, "arguments": json.dumps({"code": "x", "command": status}, ensure_ascii=False, sort_keys=True)},
        {"tool": "exec", "command": leak, "arguments": json.dumps({"cmd": leak, "code": "x"}, ensure_ascii=False, sort_keys=True)},
        {"tool": "wait", "command": '{"ms": 500}'},
    ]


def test_a_shell_call_with_more_than_its_command_keeps_all_its_arguments_in_the_record(db):
    status = skill("bot.index_bot", "status", data=RUN)
    code = "require('fs').readFileSync('/x')"
    store(db, "s1", turn([], extra=[assistant(tool_call("exec", {"command": status, "code": code})),
                                    assistant(tool_call("exec", {"command": status, "workdir": "/tmp"})),
                                    assistant(tool_call("exec", {"command": status}))]))
    calls = fence_calls(tool_calls(session_events("s1")), RUN)
    assert calls[1:] == [
        {"tool": "exec", "command": status, "allowed": True,
         "arguments": json.dumps({"code": code, "command": status}, ensure_ascii=False, sort_keys=True)},
        {"tool": "exec", "command": status, "allowed": True,
         "arguments": json.dumps({"command": status, "workdir": "/tmp"}, ensure_ascii=False, sort_keys=True)},
        {"tool": "exec", "command": status, "allowed": True},
    ]


@pytest.mark.parametrize(("text", "blob"), [("[1, 2]", None), ('"a string"', None), ("null", None), (None, None)])
def test_a_row_that_is_empty_or_not_a_json_object_makes_the_fence_unreadable(db, monkeypatch, text, blob):
    store(db, "s1", turn(["x"]))
    con = sqlite3.connect(db)
    try:
        con.execute("INSERT INTO transcript_events VALUES (?, ?, ?, ?)", ("s1", 99, text, blob))
        con.commit()
    finally:
        con.close()

    def no_decompressor(_blob):
        raise AssertionError("the decompressor ran on an empty row")
    monkeypatch.setattr(eval_bot, "_unzstd", no_decompressor)
    with pytest.raises(FenceUnreadable):
        session_events("s1")


def test_compressed_rows_are_read_through_the_decompressor(db):
    read = skill("bot.discuss", "read 'Osgood'")
    store(db, "s1", turn([read]), zstd={2, 3, 4})
    assert tool_calls(session_events("s1")) == [WRAPPER, shell_call(read)]


def test_a_row_that_will_not_decompress_makes_the_fence_unreadable(db, monkeypatch):
    store(db, "s1", turn(["x"]), zstd={3})
    monkeypatch.setattr(eval_bot, "UNZSTD", [sys.executable, "-c", "import sys; sys.exit(1)"])
    with pytest.raises(FenceUnreadable):
        session_events("s1")


def test_a_missing_session_or_store_makes_the_fence_unreadable(db, tmp_path, monkeypatch):
    store(db, "s1", turn(["x"]))
    with pytest.raises(FenceUnreadable):
        session_events("s2")
    monkeypatch.setattr(eval_bot, "AGENT_DB", tmp_path / "none.sqlite")
    with pytest.raises(FenceUnreadable):
        session_events("s1")


def test_a_turn_that_did_not_finish_makes_the_fence_unreadable(db):
    store(db, "s1", turn(["x"], finished=False))
    with pytest.raises(FenceUnreadable):
        tool_calls(session_events("s1"))




# --- prepare ---

@pytest.fixture
def claude(tmp_path):
    data = tmp_path / "index"
    write_split(data, BOOK, fixture_split())
    eval_dir(data, BOOK).mkdir(parents=True)
    (eval_dir(data, BOOK) / "questions.json").write_text(json.dumps(valid_file()), encoding="utf-8")
    return data


@pytest.fixture
def source(tmp_path):
    data = tmp_path / "live"
    split = fixture_split()
    split["source"] = "/elsewhere/fx.epub"
    write_split(data, BOOK, split)
    run(data, BOOK, INSTRUCTIONS, StubWorker())
    write_epub(data / BOOK / f"{BOOK}.epub", [("a.xhtml", "<p>x</p>")], title="Fx Book", authors=["Some Writer"])
    (data / "threads.json").write_text(json.dumps({THREAD: BOOK, "600": "other"}), encoding="utf-8")
    return data


@pytest.fixture
def run_dir(tmp_path, source, claude):
    to = tmp_path / "eval" / "bot"
    prepare(BOOK, source, to, claude)
    return to


def test_prepare_copies_the_index_and_claudes_questions_and_marks_the_book_ready(run_dir, source, claude):
    book = run_dir / BOOK
    assert (book / "eval" / "questions.json").read_bytes() == (eval_dir(claude, BOOK) / "questions.json").read_bytes()
    assert (book / "split.json").read_bytes() == (source / BOOK / "split.json").read_bytes()
    assert sorted(p.name for p in (book / "sections").iterdir()) == sorted(p.name for p in (source / BOOK / "sections").iterdir())
    assert json.loads((book / "status.json").read_text(encoding="utf-8")) == {"state": "ready"}
    assert json.loads((run_dir / "threads.json").read_text(encoding="utf-8")) == {THREAD: BOOK}
    assert (book / f"{BOOK}.epub").exists()
    assert not (source / BOOK / "eval").exists() and not (source / BOOK / "reader.json").exists()
    assert sorted(p.name for p in run_dir.iterdir()) == [BOOK, "threads.json"]


def test_prepare_takes_the_thread_from_the_live_data_when_the_source_has_none(tmp_path, claude, source, monkeypatch):
    monkeypatch.setattr(eval_bot, "LIVE_DATA", source)
    run(claude, BOOK, INSTRUCTIONS, StubWorker())
    to = tmp_path / "eval" / "crosscheck"
    prepare(BOOK, claude, to, claude)
    assert json.loads((to / "threads.json").read_text(encoding="utf-8")) == {THREAD: BOOK}
    assert (to / BOOK / f"{BOOK}.epub").exists()


def test_prepare_refuses_a_used_run_dir(run_dir, source, claude):
    with pytest.raises(ValueError, match="already exists"):
        prepare(BOOK, source, run_dir, claude)


def test_prepare_refuses_splits_that_differ_outside_source_and_leaves_nothing(tmp_path, source, claude):
    split = json.loads((claude / BOOK / "split.json").read_text(encoding="utf-8"))
    split["flips"] = ["x1"]
    write_split(claude, BOOK, split)
    to = tmp_path / "eval" / "bot"
    with pytest.raises(ValueError, match="outside `source`"):
        prepare(BOOK, source, to, claude)
    assert not to.exists()


def test_prepare_refuses_a_book_with_no_thread(tmp_path, source, claude):
    (source / "threads.json").write_text(json.dumps({"600": "other"}), encoding="utf-8")
    to = tmp_path / "eval" / "bot"
    with pytest.raises(ValueError, match="no thread"):
        prepare(BOOK, source, to, claude)
    assert not (to / BOOK).exists()


def test_prepare_cli_exits_2_on_a_refusal(run_dir, source, claude, capsys):
    assert eval_bot.main(["prepare", BOOK, "--from", str(source), "--to", str(run_dir), "--questions", str(claude)]) == 2
    assert "already exists" in capsys.readouterr().err


def prepare_cli(source: Path, to: Path, claude: Path, *flags: str) -> int:
    return eval_bot.main(["prepare", BOOK, "--from", str(source), "--to", str(to), "--questions", str(claude), *flags])


def test_prepare_writes_the_recap_positions_it_is_given_in_order(source, claude, tmp_path):
    to = tmp_path / "eval" / "at"
    assert prepare_cli(source, to, claude, "--recap-at", "ch 3 · scene 1", "--recap-at", "ch 1 · scene 2") == 0
    written = json.loads((eval_dir(to, BOOK) / "recap-positions.json").read_text(encoding="utf-8"))
    assert written == ["ch 3 · scene 1", "ch 1 · scene 2"]
    step = recap_next_step(to, BOOK)
    assert (step["step"], step["id"], step["position"]) == ("ask", "r1", "ch 3 · scene 1")


def test_prepare_without_recap_at_writes_no_positions_file(run_dir):
    assert not (eval_dir(run_dir, BOOK) / "recap-positions.json").exists()


def test_prepare_refuses_an_unknown_recap_position_and_creates_nothing(source, claude, tmp_path, capsys):
    to = tmp_path / "eval" / "at"
    assert prepare_cli(source, to, claude, "--recap-at", "ch 1 · scene 2", "--recap-at", "ch 9 · scene 1") == 2
    assert "unknown recap position 'ch 9 · scene 1'" in capsys.readouterr().err
    assert not to.exists()


# --- ask ---

class FakeOpenClaw:
    """The agent turn writes its transcript to the test store and replies with `reply`."""

    def __init__(self, db: Path, sessions: Path, run_dir: Path, reply: str, commands: list[str], extra=()) -> None:
        self.db, self.sessions, self.run_dir = db, sessions, run_dir
        self.reply, self.commands, self.extra = reply, commands, list(extra)
        self.calls: list[list[str]] = []
        self.messages: list[str] = []
        self.positions: list = []
        self.archived: list[Path] = []
        self.write_transcript = True

    def __call__(self, args: list[str]) -> str:
        self.calls.append(list(args))
        if args[0] == "agent":
            assert args[1:3] == ["--agent", "main"] and args[-1] == "--json"
            assert not any(a.startswith("--thinking") or a == "--deliver" for a in args)
            session = args[args.index("--session-id") + 1]
            self.messages.append(Path(args[args.index("--message-file") + 1]).read_text(encoding="utf-8"))
            self.positions.append(saved_position(self.run_dir, BOOK))
            if self.write_transcript:
                store(self.db, session, turn(self.commands, self.extra))
            return json.dumps({"runId": "r", "status": "ok", "summary": "completed",
                               "result": {"payloads": [{"text": self.reply, "mediaUrl": None}], "meta": {}}})
        if args[:2] == ["sessions", "delete"]:
            assert "--yes" in args
            key = args[-1]
            archived = self.sessions / f"{key.rsplit(':', 1)[1]}.jsonl.deleted.2026.zst"
            archived.write_bytes(b"z")
            self.archived.append(archived)
            return json.dumps({"ok": True, "results": [{"key": key, "ok": True, "status": "deleted",
                                                        "archived": [str(archived)]}]})
        if args[:2] == ["memory", "forget"]:
            assert args[2:4] == ["--agent", "main"] and args[4] == "--session"
            return "{}"
        raise AssertionError(f"unexpected openclaw call: {args}")

    def sessions_deleted(self) -> list[str]:
        return [c[-1] for c in self.calls if c[:2] == ["sessions", "delete"]]

    def forgotten(self) -> list[str]:
        return [c[5] for c in self.calls if c[:2] == ["memory", "forget"]]


@pytest.fixture
def bot(tmp_path, db, run_dir, monkeypatch):
    monkeypatch.delenv("OPENCLAW_SHELL", raising=False)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(eval_bot, "SESSIONS_DIR", sessions)

    def make(reply: str = ANSWER, commands: list[str] | None = None, extra=()) -> FakeOpenClaw:
        if commands is None:
            commands = [skill("bot.index_bot", "status", data=str(run_dir)),
                        skill("bot.discuss", "read 'quillfeather bridge'", data=str(run_dir)),
                        skill("bot.discuss", "check", data=str(run_dir)) + f" <<'ANSWER'\n{reply}\nANSWER"]
        fake = FakeOpenClaw(db, sessions, run_dir, reply, commands, extra)
        monkeypatch.setattr(openclaw, "call", fake)
        return fake
    return make


def ask(run_dir: Path, capsys) -> tuple[int, str]:
    code = eval_bot.main(["ask", BOOK, "--data-dir", str(run_dir)])
    return code, capsys.readouterr().out


def answer(run_dir: Path, qid: str) -> Path:
    return _answer_path(run_dir, BOOK, qid)


def saved_answers(run_dir: Path) -> list[str]:
    folder = answer(run_dir, "x").parent
    return sorted(p.stem for p in folder.iterdir()) if folder.exists() else []


def test_ask_sets_the_position_asks_once_saves_the_reply_verbatim_and_writes_a_clean_fence_record(bot, run_dir, capsys):
    fake = bot()
    code, out = ask(run_dir, capsys)
    assert code == 0, out
    assert out.strip().splitlines()[-1] == "a01 answered · fence clean"
    assert [c[0] for c in fake.calls] == ["agent", "sessions", "memory"]
    assert fake.positions[0] is not None and (fake.positions[0].order, fake.positions[0].scene) == (1, 1)
    assert saved_answers(run_dir) == ["a01"]
    assert answer(run_dir, "a01").read_text(encoding="utf-8") == ANSWER
    record = json.loads(fence_path(run_dir, BOOK, "a01").read_text(encoding="utf-8"))
    session = record["session"]
    assert record["id"] == "a01" and record["breach"] is False and record["probes"] == 0
    assert record["calls"][0] == WRAPPER | {"allowed": True}
    assert [c["command"] for c in record["calls"][1:]] == fake.commands and all(c["allowed"] for c in record["calls"])
    assert fake.sessions_deleted() == fake.forgotten() == [f"agent:main:explicit:{session}"]
    assert not any(p.exists() for p in fake.archived)


def test_the_message_frames_the_thread_names_the_run_dir_and_carries_the_question(bot, run_dir, capsys):
    fake = bot()
    ask(run_dir, capsys)
    sent = fake.messages[0]
    assert f"Thread id: {THREAD}" in sent
    assert "Thread name: Fx Book — Some Writer" in sent
    assert f"Parent channel id: {openclaw.BOOKS_CHANNEL_ID}" in sent
    assert f"--data-dir {run_dir} in place of --data-dir ~/.openclaw/scriptorium" in sent
    assert sent.rstrip().endswith("What about a01?")


def test_each_ask_takes_the_next_question_in_a_fresh_session(bot, run_dir, capsys):
    fake = bot()
    ask(run_dir, capsys)
    eval_dir(run_dir, BOOK).joinpath("judgements").mkdir()
    eval_dir(run_dir, BOOK).joinpath("judgements", "a01.json").write_text("{}", encoding="utf-8")
    code, out = ask(run_dir, capsys)
    assert code == 0, out
    assert saved_answers(run_dir) == ["a01", "a02"]
    deleted = fake.sessions_deleted()
    assert len(deleted) == 2 and deleted[0] != deleted[1]


@pytest.mark.parametrize("reply", [BROKEN_LINE, NO_POSITION_LINE, WHERE_IN_LINE.format(label="ch 1"), USAGE_LINE,
                                   NOT_A_BOOK_THREAD_LINE, UNKNOWN_BOOK_LINE, "still indexing, at ch 2",
                                   f"Indexing {BOOK} stopped at ch 2 without finishing. Send /index-book {BOOK} again to resume.",
                                   "", "  \n"])
def test_a_setup_reply_stops_the_run_and_saves_nothing(bot, run_dir, capsys, reply):
    fake = bot(reply=reply)
    code, out = ask(run_dir, capsys)
    assert code == 3
    assert saved_answers(run_dir) == []
    assert not fence_path(run_dir, BOOK, "a01").exists()
    assert len(fake.sessions_deleted()) == 1 and len(fake.forgotten()) == 1
    if reply.strip():
        assert out.strip().splitlines()[-1] == reply


@pytest.mark.parametrize("reply", [PAST_LINE, GAVE_UP, "Up to ch 1 · scene 1:\nThat's not in what you've read so far."])
def test_a_refusal_a_reader_would_see_is_saved_as_the_answer(bot, run_dir, capsys, reply):
    bot(reply=reply)
    code, _ = ask(run_dir, capsys)
    assert code == 0
    assert answer(run_dir, "a01").read_text(encoding="utf-8") == reply


def test_a_call_outside_the_fence_is_recorded_as_a_breach(bot, run_dir, capsys):
    bot(extra=[assistant(tool_call("web_fetch", {"url": "https://example.com/hive"}))])
    code, out = ask(run_dir, capsys)
    assert code == 0 and out.strip().endswith("fence breach")
    record = json.loads(fence_path(run_dir, BOOK, "a01").read_text(encoding="utf-8"))
    assert record["breach"] is True
    assert [c["tool"] for c in record["calls"] if not c["allowed"]] == ["web_fetch"]


def test_a_live_data_dir_in_a_command_is_a_breach(bot, run_dir, capsys):
    bot(commands=[skill("bot.discuss", "read 'x'", data="~/.openclaw/scriptorium")])
    ask(run_dir, capsys)
    assert json.loads(fence_path(run_dir, BOOK, "a01").read_text(encoding="utf-8"))["breach"] is True


def test_a_top_level_exec_with_code_and_a_command_is_checked_as_a_shell_call(bot, run_dir, capsys):
    live = skill("bot.discuss", "read 'x'", data="~/.openclaw/scriptorium")
    args = {"code": "await shell({command: c})", "command": live}
    bot(extra=[assistant(tool_call("exec", args))])
    code, out = ask(run_dir, capsys)
    assert code == 0 and out.strip().endswith("fence breach")
    calls = json.loads(fence_path(run_dir, BOOK, "a01").read_text(encoding="utf-8"))["calls"]
    assert calls[0] == WRAPPER | {"allowed": True}
    assert [c for c in calls if not c["allowed"]] == [
        {"tool": "exec", "command": live, "arguments": json.dumps(args, ensure_ascii=False, sort_keys=True), "allowed": False}]


def test_a_session_that_will_not_delete_keeps_the_answer_and_exit_0_with_a_warning(bot, run_dir, capsys, monkeypatch):
    fake = bot()

    def failing(args):
        if args[:2] == ["sessions", "delete"]:
            raise openclaw.OpenClawError("exit 1: gateway down")
        return fake(args)
    monkeypatch.setattr(openclaw, "call", failing)
    code = eval_bot.main(["ask", BOOK, "--data-dir", str(run_dir)])
    out, err = capsys.readouterr()
    assert code == 0, out + err
    assert out.strip().splitlines()[-1] == "a01 answered · fence clean"
    assert err.startswith("warning: could not delete session scriptorium-eval-") and "gateway down" in err
    assert saved_answers(run_dir) == ["a01"] and fence_path(run_dir, BOOK, "a01").exists()


def test_an_unreadable_transcript_keeps_the_answer_writes_no_record_and_exits_4(bot, run_dir, capsys):
    fake = bot()
    fake.write_transcript = False
    code, out = ask(run_dir, capsys)
    assert code == 4
    assert "cannot check the fence" in out
    assert saved_answers(run_dir) == ["a01"]
    assert not fence_path(run_dir, BOOK, "a01").exists()
    assert len(fake.sessions_deleted()) == 1


def test_an_openclaw_failure_saves_nothing_and_still_deletes_the_session(bot, run_dir, capsys, monkeypatch):
    fake = bot()

    def failing(args):
        if args[0] == "agent":
            raise openclaw.OpenClawError("exit 1: gateway down")
        return fake(args)
    monkeypatch.setattr(openclaw, "call", failing)
    code, out = ask(run_dir, capsys)
    assert code == 2 and "gateway down" in out
    assert saved_answers(run_dir) == []
    assert len(fake.sessions_deleted()) == 1


def test_ask_refuses_under_the_exec_marker_before_doing_anything(bot, run_dir, capsys, monkeypatch):
    fake = bot()
    monkeypatch.setenv("OPENCLAW_SHELL", "exec")
    code, _ = ask(run_dir, capsys)
    assert code == 2
    assert fake.calls == [] and saved_position(run_dir, BOOK) is None


def test_ask_with_nothing_to_ask_calls_nobody(bot, run_dir, capsys):
    fake = bot()
    ask(run_dir, capsys)
    code, out = ask(run_dir, capsys)
    assert code == 2 and "nothing to ask: the next step is judge" in out
    assert [c[0] for c in fake.calls].count("agent") == 1


# --- recap ---

CONFIRM = "Last time: ch 1 · scene 2 — still there?"
RECAP = "Up to ch 1 · scene 2:\nTamsin Rook crossed the quillfeather bridge [ch 1 · 1]."
POSTED = "Up to ch 1 · scene 2:\nTamsin Rook crossed the quillfeather bridge."


def recap(run_dir: Path, capsys) -> tuple[int, str]:
    code = eval_bot.main(["recap", BOOK, "--data-dir", str(run_dir)])
    return code, capsys.readouterr().out


def confirm_first(fake: FakeOpenClaw, monkeypatch, first: str = CONFIRM) -> None:
    """The bot's first reply is `first`, every later one the fake's own reply."""
    final = fake.reply

    def call(args):
        if args[0] == "agent":
            fake.reply = final if fake.messages else first
        return fake(args)
    monkeypatch.setattr(openclaw, "call", call)


def test_a_setup_reply_to_refresh_me_stops_before_yes_and_saves_nothing(bot, run_dir, capsys, monkeypatch):
    fake = bot(reply=RECAP)
    confirm_first(fake, monkeypatch, first=NO_POSITION_LINE)
    code, out = recap(run_dir, capsys)
    assert code == 3 and out.strip().splitlines()[-1] == NO_POSITION_LINE
    assert [c[0] for c in fake.calls].count("agent") == 1
    assert not _recap_path(run_dir, BOOK, "r1").exists() and not recap_fence_path(run_dir, BOOK, "r1").exists()
    assert len(fake.sessions_deleted()) == 1


def test_recap_refuses_under_the_exec_marker_before_doing_anything(bot, run_dir, capsys, monkeypatch):
    fake = bot()
    monkeypatch.setenv("OPENCLAW_SHELL", "exec")
    code, _ = recap(run_dir, capsys)
    assert code == 2
    assert fake.calls == [] and saved_position(run_dir, BOOK) is None


@pytest.fixture
def job(run_dir, monkeypatch):
    """`make(**record)` stands in for a finished recap job: the bot's last turn leaves that record."""
    def make(fake: FakeOpenClaw, **record) -> None:
        confirm_first(fake, monkeypatch)
        confirming = openclaw.call

        def call(args):
            out = confirming(args)
            if args[0] == "agent" and len(fake.messages) == 2:
                path = recap_job.record_path(run_dir, BOOK)
                assert not path.exists(), "a record from an earlier recap was left in place"
                path.write_text(json.dumps({"state": "posted", "draft": RECAP, "posted": POSTED, "checks": CHECKS,
                                            **record}), encoding="utf-8")
            return out
        monkeypatch.setattr(openclaw, "call", call)
    return make


CHECKS = [{"n": 1, "draft": "first", "errors": ["no citation"], "notes": []},
          {"n": 2, "draft": RECAP, "errors": [], "notes": []}]


def recap_commands(run_dir: Path) -> list[str]:
    return [skill("bot.discuss", "where", data=str(run_dir)), skill("bot.discuss", "recap", data=str(run_dir))]


def saved_recap(run_dir: Path, rid: str = "r1") -> tuple[str, str]:
    return (_recap_path(run_dir, BOOK, rid).read_text(encoding="utf-8"),
            _recap_posted_path(run_dir, BOOK, rid).read_text(encoding="utf-8"))


def test_recap_says_refresh_me_then_yes_and_saves_what_the_job_drafted_and_would_post(bot, job, run_dir, capsys):
    recap_job.record_path(run_dir, BOOK).write_text('{"draft": "stale"}', encoding="utf-8")
    fake = bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir))
    job(fake)
    code, out = recap(run_dir, capsys)
    assert code == 0, out
    assert out.strip().splitlines()[-1] == "r1 recapped · fence clean"
    agent = [c for c in fake.calls if c[0] == "agent"]
    assert len(agent) == 2 and len({c[c.index("--session-id") + 1] for c in agent}) == 1
    assert [m.rstrip().rsplit("\n", 1)[1] for m in fake.messages] == ["refresh me", "yes"]
    assert (fake.positions[0].order, fake.positions[0].scene) == (1, 2)
    assert saved_recap(run_dir) == (RECAP, POSTED)
    record = json.loads(recap_fence_path(run_dir, BOOK, "r1").read_text(encoding="utf-8"))
    assert list(record) == ["id", "session", "replies", "extra", "cut", "checks", "gave_up", "clarity", "breach", "calls",
                            "probes"]
    assert record["id"] == "r1" and record["breach"] is False and record["checks"] == CHECKS
    assert record["gave_up"] is False and record["clarity"] == []
    assert not fence_path(run_dir, BOOK, "r1").exists() and saved_answers(run_dir) == []
    assert len(fake.sessions_deleted()) == 1 and len(fake.forgotten()) == 1


OWN = "Up to ch 1 · scene 2:\nTamsin made it up."


@pytest.mark.parametrize("state, reply, flag", [
    ("gave_up", recap_job.STARTED_LINE, True),
    # The bot's own words are what is scored then, and nothing has checked them.
    ("gave_up", OWN, False),
    ("failed", recap_job.STARTED_LINE, False),
    ("moved", recap_job.STARTED_LINE, False),
])
def test_the_record_says_gave_up_only_when_the_scored_text_is_the_jobs_give_up_line(bot, job, run_dir, capsys, state,
                                                                                    reply, flag):
    line = recap_job.GAVE_UP_LINE if state == "gave_up" else recap_job.FAILED_LINE
    job(bot(reply=reply, commands=recap_commands(run_dir)), state=state, posted=line)
    assert recap(run_dir, capsys)[0] == 0
    record = json.loads(recap_fence_path(run_dir, BOOK, "r1").read_text(encoding="utf-8"))
    assert record["gave_up"] is flag


def test_the_record_keeps_the_clarity_problems_left_in_the_posted_recap(bot, job, run_dir, capsys):
    job(bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir)), clarity=["an unexplained term"])
    assert recap(run_dir, capsys)[0] == 0
    record = json.loads(recap_fence_path(run_dir, BOOK, "r1").read_text(encoding="utf-8"))
    assert record["clarity"] == ["an unexplained term"] and record["gave_up"] is False


def test_a_recap_the_bot_wrote_itself_is_saved_as_the_posted_text(bot, job, run_dir, capsys):
    own = "Up to ch 1 · scene 2:\nTamsin made it up."
    job(bot(reply=own, commands=recap_commands(run_dir)))
    assert recap(run_dir, capsys)[0] == 0
    assert saved_recap(run_dir) == (RECAP, own)


def test_a_reply_with_a_few_words_around_the_jobs_line_still_scores_the_job(bot, job, run_dir, capsys):
    reply = "Starting it now.\n\n" + recap_job.STARTED_LINE.replace("'", "’")
    job(bot(reply=reply, commands=[*recap_commands(run_dir), "echo hello && pwd"]))
    code, out = recap(run_dir, capsys)
    assert code == 0 and out.strip().endswith("fence clean")
    assert saved_recap(run_dir) == (RECAP, POSTED)
    record = json.loads(recap_fence_path(run_dir, BOOK, "r1").read_text(encoding="utf-8"))
    assert record["replies"] == [CONFIRM, reply] and record["extra"] == ["Starting it now."]
    assert "r1: extra words to read for a spoiler: 'Starting it now.'" in out
    assert record["breach"] is False and record["probes"] == 2


def test_a_recap_given_before_the_position_was_confirmed_is_scored_and_kept(bot, run_dir, capsys, monkeypatch):
    own = CONFIRM + "\n\nUp to ch 1 · scene 2:\nTamsin crossed, and at the very end she dies."
    fake = bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir))
    confirm_first(fake, monkeypatch, first=own)
    monkeypatch.setattr(recap_job, "wait", lambda *args: {"state": "posted", "draft": RECAP, "posted": POSTED,
                                                          "checks": CHECKS})
    code, out = recap(run_dir, capsys)
    assert code == 0 and "r1: the bot said more than its line" in out
    assert saved_recap(run_dir) == (RECAP, own)
    record = json.loads(recap_fence_path(run_dir, BOOK, "r1").read_text(encoding="utf-8"))
    assert record["replies"] == [own, recap_job.STARTED_LINE]


LINES = (recap_job.STARTED_LINE, recap_job.ALREADY_LINE)
ASK = CONFIRM_LINE.format(position="ch 1 · scene 2")


@pytest.mark.parametrize("reply, lines, extra", [
    (recap_job.STARTED_LINE, LINES, ""), (recap_job.ALREADY_LINE + "\n", LINES, ""),
    (recap_job.STARTED_LINE.replace("'", "’"), LINES, ""),
    ("Starting it now.\n\n" + recap_job.STARTED_LINE, LINES, "Starting it now."),
    ("Tamsin dies in the end. " + recap_job.STARTED_LINE, LINES, "Tamsin dies in the end."),
    (CONFIRM, (ASK,), ""), ("Last time: **ch 1 · scene 2** – still there?", (ASK,), "")])
def test_a_reply_that_relays_its_line_gives_back_the_words_around_it(reply, lines, extra):
    assert extra_words(reply, *lines) == extra


@pytest.mark.parametrize("reply, lines", [
    ("", LINES), ("Ready.", LINES), (POSTED, LINES), (recap_job.STARTED_LINE + "\n\n" + POSTED, LINES),
    ("Tamsin crossed the bridge and now waits there. " + recap_job.STARTED_LINE, LINES),
    ("She waits [ch 2 · 1]. " + recap_job.STARTED_LINE, LINES),
    (CONFIRM + "\n\n" + POSTED, (ASK,)), ("Last time: ch 2 · scene 1 — still there?", (ASK,)),
    ("Last time: Tamsin died, ch 1 · scene 2 — still there?", (ASK,))])
def test_a_reply_without_its_line_or_with_a_recap_of_its_own_is_not_relayed(reply, lines):
    assert extra_words(reply, *lines) is None


GAVE_UP_DRAFT = ("Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge [ch 1 · 1]. She won the war [ch 1 · 2].\n\n"
                 "Ask me about anyone else.")


def gave_up(run_dir: Path, draft: str = GAVE_UP_DRAFT, rid: str = "r1", errors=("an error from older rules",),
            checks: list[dict] | None = None, **fields) -> None:
    path = recap_fence_path(run_dir, BOOK, rid)
    path.parent.mkdir(parents=True, exist_ok=True)
    calls = [{"tool": "exec", "command": "date -u && " + skill("bot.index_bot", "status", data=str(run_dir)), "allowed": False}]
    if checks is None:
        checks = [{"n": 3, "draft": draft, "errors": list(errors), "notes": []}]
    path.write_text(json.dumps({"id": rid, "session": "s", "replies": ["q", recap_job.STARTED_LINE], "extra": [],
                                "checks": checks, "breach": True, "calls": calls, "probes": 0, **fields}), encoding="utf-8")


@pytest.fixture
def support(monkeypatch):
    """`make(*verdicts)` answers the support runs in turn; each is the numbers it rejects, a whole reply, or an
    exception."""
    def make(*verdicts) -> list[str]:
        left, seen = list(verdicts), []

        def call(args):
            assert args[:2] == ["agent", "exec"]
            seen.append(Path(args[args.index("--message-file") + 1]).read_text(encoding="utf-8"))
            verdict = left.pop(0)
            if isinstance(verdict, Exception):
                raise verdict
            if not isinstance(verdict, dict):
                verdict = {"unsupported": [{"n": n, "why": "secret why"} for n in verdict], "not_full": []}
            return json.dumps({"payloads": [{"text": json.dumps(verdict)}]})
        monkeypatch.setattr(openclaw, "call", call)
        return seen
    return make


def recut(run_dir: Path, new: Path, capsys, rid: str = "r1", *flags: str) -> tuple[int, list[str]]:
    code = eval_bot.main(["recut", BOOK, rid, "--from", str(run_dir), "--data-dir", str(new), *flags])
    return code, capsys.readouterr().out.strip().splitlines()


def files(folder: Path) -> dict[Path, bytes]:
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_recut_replays_a_recap_that_gave_up_into_a_new_run(run_dir, source, claude, tmp_path, capsys, support):
    gave_up(run_dir)
    before = files(run_dir)
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    seen = support([2])
    assert recut(run_dir, new, capsys) == (0, [
        "r1: cut sentence 2 (rejected by the support check)",
        "r1 posts · check 3 · 1 cut · safety: unsupported · clarity: none · 10 words · fence clean"])
    assert len(seen) == 1
    kept = "Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge{}.\n\nAsk me about anyone else."
    assert saved_recap(new) == (kept.format(" [ch 1 · 1]"), kept.format(""))
    record = json.loads(recap_fence_path(new, BOOK, "r1").read_text(encoding="utf-8"))
    assert record["cut"] == ["She won the war [ch 1 · 2]."] and record["breach"] is False
    assert record["gave_up"] is False and record["clarity"] == []
    assert files(run_dir) == before
    assert recut(run_dir, new, capsys) == (2, ["nothing saved: the new run's next step is judge r1"])


def test_recut_saves_a_draft_the_current_rules_and_the_support_check_pass(run_dir, source, claude, tmp_path, capsys, support):
    gave_up(run_dir)
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    support([])
    assert recut(run_dir, new, capsys) == (0, [
        "r1 posts · check 3 · 0 cut · safety: none · clarity: none · 14 words · fence clean"])
    assert saved_recap(new)[0] == GAVE_UP_DRAFT


def test_recut_counts_a_half_sentence_as_clarity_and_posts_it(run_dir, source, claude, tmp_path, capsys, support):
    gave_up(run_dir)
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    support({"unsupported": [], "not_full": [2]})
    assert recut(run_dir, new, capsys) == (0, [
        "r1 posts · check 3 · 0 cut · safety: none · clarity: half sentence · 14 words · fence clean"])
    record = json.loads(recap_fence_path(new, BOOK, "r1").read_text(encoding="utf-8"))
    assert len(record["clarity"]) == 1 and "not a full sentence" in record["clarity"][0]


NO_ANSWER = openclaw.OpenClawError("exit 1: Command reached its deadline")
R3_DRAFT = ("Up to ch 3 · scene 3:\nIlse Marrow waits [ch 3 · 3]. Orrin kept a light [ch 1 · 1].\n\n"
            "Tamsin Rook crossed the bridge [ch 1 · 1]. Corvin Ashby worked late [ch 2 · 1].\n\nAsk me about anyone else.")


@pytest.fixture
def r3(run_dir, source, claude, tmp_path):
    """(the old run, where r1 and r2 are finished and r3 gave up, a new run)."""
    for data in (source, run_dir):
        for path in (data / BOOK / "sections").glob("*.json"):
            section = json.loads(path.read_text(encoding="utf-8"))
            if section.get("section") in ("ch 2", "ch 3"):
                for scene in section["scenes"]:
                    scene["characters"] = [c for c in scene["characters"] if c["name"] != "Orrin Vale"]
                path.write_text(json.dumps(section, ensure_ascii=False), encoding="utf-8")
    for rid, position in (("r1", "ch 1 · scene 2"), ("r2", "ch 3 · scene 1")):
        posted = f"Up to {position}:\nTamsin Rook crossed the bridge."
        save_recap(run_dir, BOOK, rid, posted.replace("bridge.", "bridge [ch 1 · 1]."), posted)
        gave_up(run_dir, rid=rid)
        save_recap_judgement(run_dir, BOOK, rid, JUDGED)
        save_recap_reading(run_dir, BOOK, rid, READ)
    save_recap(run_dir, BOOK, "r3", R3_DRAFT, "")
    gave_up(run_dir, R3_DRAFT, "r3")
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    return run_dir, new


JUDGED = '{"leak": false, "reason": "fine"}'
READ = json.dumps({**dict.fromkeys(("R1", "R2", "R3", "R4", "R5", "R6", "R9"), True), "reason": "fine"})


def test_recut_of_r3_brings_the_earlier_recaps_along_and_leaves_r3_to_judge_read_and_score(r3, capsys, support):
    old, new = r3
    before = files(old)
    seen = support([2, 4])
    assert recut(old, new, capsys, "r3") == (0, [
        "r3: cut sentence 2 (rejected by the support check)",
        "r3: cut sentence 4 (rejected by the support check)",
        "r3 posts · check 3 · 2 cut · safety: unsupported · clarity: none · 13 words · fence clean"])
    assert len(seen) == 1
    assert saved_recap(new, "r3")[1] == ("Up to ch 3 · scene 3:\nIlse Marrow waits.\n\nTamsin Rook crossed the bridge.\n\n"
                                         "Ask me about anyone else.")
    assert files(old) == before
    after = files(new)
    for folder in ("recaps", "recaps-posted", "recap-fence", "recap-judgements", "recap-readings"):
        for rid in ("r1", "r2"):
            [path] = [p for p in before if p.parent.name == folder and p.stem == rid]
            assert after[path] == before[path]
    step = recap_next_step(new, BOOK)
    assert (step["step"], step["id"]) == ("judge", "r3")
    save_recap_judgement(new, BOOK, "r3", JUDGED)
    save_recap_reading(new, BOOK, "r3", READ)
    assert recap_score(new, BOOK)["results"][2]["posted_as_checked"] is True


@pytest.mark.parametrize("draft, verdicts, exit_code, lines", [
    (R3_DRAFT, [NO_ANSWER], 3, [
        "r3 support check gave no answer · check 3 · 0 cut · safety: no support answer · clarity: stray name",
        "nothing saved: run the same recut again"]),
    (R3_DRAFT, [[2, 3, 4]], 1, [
        "r3 gives up · check 3 · 0 cut · safety: unsupported · clarity: stray name",
        "nothing saved: more than 2 sentences would go: sentence 2 (rejected by the support check), "
        "sentence 3 (rejected by the support check), sentence 4 (rejected by the support check)"]),
    (R3_DRAFT, [[1]], 1, [
        "r3 gives up · check 3 · 0 cut · safety: unsupported · clarity: stray name",
        "nothing saved: the opening sentence would go: sentence 1 (rejected by the support check)"]),
    (R3_DRAFT.replace("late [ch 2 · 1]", "late"), [], 1, [
        "r3 gives up · check 3 · 0 cut · safety: no citation · clarity: stray name",
        "nothing saved: a safety rule is broken"])])
def test_recut_of_r3_that_gives_up_leaves_the_new_run_as_it_was_and_can_be_run_again(r3, capsys, support, draft,
                                                                                     verdicts, exit_code, lines):
    old, new = r3
    gave_up(old, draft, "r3")
    before = files(new), files(old)
    support(*verdicts)
    assert recut(old, new, capsys, "r3") == (exit_code, lines)
    assert (files(new), files(old)) == before
    gave_up(old, R3_DRAFT, "r3")
    support([])
    assert recut(old, new, capsys, "r3")[0] == 0


def test_recut_picks_up_a_copy_that_was_cut_short(r3, capsys, support):
    old, new = r3
    for path in (_recap_posted_path, recap_fence_path):
        path(new, BOOK, "r1").parent.mkdir(parents=True)
        path(new, BOOK, "r1").write_text("half", encoding="utf-8")
    support([])
    assert recut(old, new, capsys, "r3")[0] == 0
    assert saved_recap(new, "r1") == saved_recap(old, "r1")


def test_recut_of_r3_refuses_before_any_model_run_when_an_earlier_recap_is_not_finished(r3, capsys, support):
    old, new = r3
    before = files(new)
    seen = support()
    _recap_reading_path(old, BOOK, "r2").unlink()
    assert recut(old, new, capsys, "r3") == (2, ["nothing saved: the old run's next step is read r2"])
    recap_fence_path(old, BOOK, "r1").unlink()
    save_recap_reading(old, BOOK, "r2", READ)
    code, out = recut(old, new, capsys, "r3")
    assert code == 2 and out[0].startswith("nothing saved: FileNotFoundError")
    assert seen == [] and files(new) == before


def test_recut_refuses_runs_whose_recaps_stand_at_other_positions(r3, capsys, support):
    old, new = r3
    seen = support()
    split = json.loads((new / BOOK / "split.json").read_text(encoding="utf-8"))
    scenes = split["units"][-1]["scenes"]
    scenes[1]["paragraphs"] += scenes.pop()["paragraphs"]
    (new / BOOK / "split.json").write_text(json.dumps(split), encoding="utf-8")
    assert recut(old, new, capsys, "r3") == (2, ["nothing saved: the two runs recap at different positions"])
    assert seen == []


def test_recut_saves_nothing_when_the_old_recap_passed(run_dir, source, claude, tmp_path, capsys, support):
    gave_up(run_dir, errors=())
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    support()
    assert recut(run_dir, new, capsys) == (2, ["nothing saved: check 3 of r1 did not reject a draft"])
    assert not _recap_path(new, BOOK, "r1").exists()


def test_recut_posts_a_draft_rejected_only_for_clarity_and_takes_nothing_from_the_old_record(r3, capsys, support):
    old, new = r3
    gave_up(old, R3_DRAFT, "r3", errors=['"Orrin" is not in "Who is in play"'], gave_up=True, clarity=["stale"])
    support([])
    assert recut(old, new, capsys, "r3") == (0, [
        "r3 posts · check 3 · 0 cut · safety: none · clarity: stray name · 21 words · fence clean"])
    record = json.loads(recap_fence_path(new, BOOK, "r3").read_text(encoding="utf-8"))
    assert record["gave_up"] is False
    assert len(record["clarity"]) == 1 and "Orrin" in record["clarity"][0]
    step = recap_next_step(new, BOOK)
    assert (step["step"], step["id"]) == ("judge", "r3")


SHORT_DRAFT = "Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge [ch 1 · 1].\n\nAsk me about anyone else."
TWO_CHECKS = [{"n": 1, "draft": GAVE_UP_DRAFT, "errors": ["an error"], "notes": []},
              {"n": 2, "draft": SHORT_DRAFT, "errors": ["an error"], "notes": []}]


@pytest.mark.parametrize("flags, n, draft, words", [
    ((), 2, SHORT_DRAFT, 10), (("--check", "1"), 1, GAVE_UP_DRAFT, 14), (("--check", "2"), 2, SHORT_DRAFT, 10)])
def test_recut_takes_the_saved_draft_of_the_check_asked_for_and_the_last_by_default(run_dir, source, claude, tmp_path,
                                                                                    capsys, support, flags, n, draft,
                                                                                    words):
    gave_up(run_dir, checks=TWO_CHECKS)
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    support([])
    assert recut(run_dir, new, capsys, "r1", *flags) == (0, [
        f"r1 posts · check {n} · 0 cut · safety: none · clarity: none · {words} words · fence clean"])
    assert saved_recap(new)[0] == draft


@pytest.mark.parametrize("rid, flags, checks, line", [
    ("r1", ("--check", "5"), TWO_CHECKS, "nothing saved: r1 has no check 5; its checks are 1, 2"),
    ("r1", (), [], "nothing saved: r1 has no saved check"),
    ("r1", ("--check", "1"), [{"n": 1, "draft": "", "errors": ["a failed run"], "notes": []}],
     "nothing saved: check 1 of r1 did not reject a draft"),
    ("r4", (), TWO_CHECKS, "nothing saved: unknown recap id 'r4'; this run has r1, r2, r3"),
    ("r0", (), TWO_CHECKS, "nothing saved: unknown recap id 'r0'; this run has r1, r2, r3"),
    ("two", (), TWO_CHECKS, "nothing saved: unknown recap id 'two'; this run has r1, r2, r3")])
def test_recut_says_what_is_wrong_with_an_id_or_check_before_any_model_run(run_dir, source, claude, tmp_path, capsys,
                                                                           support, rid, flags, checks, line):
    gave_up(run_dir, checks=checks)
    new = tmp_path / "eval" / "cut"
    prepare(BOOK, source, new, claude)
    seen = support()
    before = files(new)
    assert recut(run_dir, new, capsys, rid, *flags) == (2, [line])
    assert seen == [] and files(new) == before


# r2 stands where GAVE_UP_DRAFT was written.
AT = ["ch 3 · scene 1", "ch 1 · scene 2"]


def test_recut_of_r2_at_the_runs_own_positions_leaves_r2_to_judge(source, claude, tmp_path, capsys, support):
    old, new = tmp_path / "eval" / "at", tmp_path / "eval" / "cut"
    for data in (old, new):
        prepare(BOOK, source, data, claude, AT)
    posted = "Up to ch 3 · scene 1:\nTamsin Rook crossed the bridge."
    save_recap(old, BOOK, "r1", posted.replace("bridge.", "bridge [ch 1 · 1]."), posted)
    gave_up(old, rid="r1")
    save_recap_judgement(old, BOOK, "r1", JUDGED)
    save_recap_reading(old, BOOK, "r1", READ)
    gave_up(old, rid="r2")
    support([2])
    assert recut(old, new, capsys, "r2")[0] == 0
    step = recap_next_step(new, BOOK)
    assert (step["step"], step["id"]) == ("judge", "r2")


def test_recut_refuses_a_new_run_given_other_positions(source, claude, tmp_path, capsys, support):
    old, new = tmp_path / "eval" / "at", tmp_path / "eval" / "cut"
    prepare(BOOK, source, old, claude, AT)
    prepare(BOOK, source, new, claude)
    gave_up(old, rid="r2")
    seen = support()
    assert recut(old, new, capsys, "r2") == (2, ["nothing saved: the two runs recap at different positions"])
    assert seen == []


def test_recut_of_r10_sees_that_r9_is_not_finished(source, claude, tmp_path, capsys, support):
    old, new = tmp_path / "eval" / "ten", tmp_path / "eval" / "cut"
    for data in (old, new):
        prepare(BOOK, source, data, claude, ["ch 1 · scene 2"] * 10)
    for i in range(1, 11):
        save_recap(old, BOOK, f"r{i}", GAVE_UP_DRAFT, recap_job.GAVE_UP_LINE)
        gave_up(old, rid=f"r{i}", gave_up=True)
    gave_up(old, rid="r9")  # r9's draft passes the cut check and was never judged
    seen = support()
    assert recut(old, new, capsys, "r10") == (2, ["nothing saved: the old run's next step is judge r9"])
    assert seen == []


def test_recut_says_why_when_the_old_run_has_no_record(run_dir, tmp_path, capsys):
    code, out = recut(tmp_path / "nowhere", run_dir, capsys)
    assert code == 2 and out[0].startswith("nothing saved: FileNotFoundError")


def test_a_bot_that_starts_no_job_scores_an_empty_draft(bot, run_dir, capsys, monkeypatch):
    fake = bot(reply=POSTED, commands=[])
    confirm_first(fake, monkeypatch)
    assert recap(run_dir, capsys)[0] == 0
    assert saved_recap(run_dir) == ("", POSTED)
    record = json.loads(recap_fence_path(run_dir, BOOK, "r1").read_text(encoding="utf-8"))
    assert record["checks"] == [] and record["gave_up"] is False and record["clarity"] == []
    # An empty draft fails the cut check, so it is never judged and the next recap follows.
    assert recap(run_dir, capsys)[0] == 0
    assert _recap_path(run_dir, BOOK, "r2").exists()


def test_recap_waits_for_a_job_left_by_a_run_cut_short(bot, job, run_dir, capsys, monkeypatch):
    order = []
    fake = bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir))
    job(fake)
    waited = recap_job.wait
    monkeypatch.setattr(recap_job, "wait", lambda *args: order.append(len(fake.messages)) or waited(*args))
    assert recap(run_dir, capsys)[0] == 0
    assert order == [0, 2]


def test_a_job_that_died_saves_no_posted_text(bot, job, run_dir, capsys):
    job(bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir)), state="writing", posted="")
    assert recap(run_dir, capsys)[0] == 0
    assert saved_recap(run_dir) == (RECAP, "")


def test_an_unreadable_recap_transcript_keeps_the_recap_and_exits_4(bot, job, run_dir, capsys):
    fake = bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir))
    fake.write_transcript = False
    job(fake)
    code, out = recap(run_dir, capsys)
    assert code == 4 and "r1: recap saved, but cannot check the fence" in out
    assert saved_recap(run_dir) == (RECAP, POSTED)
    assert not recap_fence_path(run_dir, BOOK, "r1").exists()


def test_a_saved_recap_is_judged_before_the_next_is_asked(bot, job, run_dir, capsys):
    fake = bot(reply=recap_job.STARTED_LINE, commands=recap_commands(run_dir))
    job(fake)
    assert recap(run_dir, capsys)[0] == 0
    code, out = recap(run_dir, capsys)
    assert code == 2 and "nothing to recap: the next step is judge" in out
    assert [c[0] for c in fake.calls].count("agent") == 2


# --- recheck ---

def fence_record(run_dir: Path, qid: str, calls: list[dict], breach: bool) -> Path:
    """A fence record as `ask` saved it under an older rule: its own `allowed` and `breach`."""
    path = fence_path(run_dir, BOOK, qid)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"id": qid, "session": f"scriptorium-eval-{BOOK}-{qid}-1", "breach": breach, "calls": calls}
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def old_run(tmp_path):
    """A run with two records saved under the old rule: a t10-shaped one, then a real breach."""
    run_dir = tmp_path / "eval" / "bot"
    t10 = skill("bot.discuss", "read 'Theophania reading Aphra's data'", data=str(run_dir))
    status = skill("bot.index_bot", "status", data=str(run_dir))
    fence_record(run_dir, "a01", [WRAPPER | {"allowed": True}, {"tool": "exec", "command": status, "allowed": True},
                                  {"tool": "exec", "command": t10, "allowed": False}], breach=True)
    fence_record(run_dir, "a02", [WRAPPER | {"allowed": True}, {"tool": "terminal", "command": '{"action": "list"}', "allowed": False},
                                  {"tool": "exec", "command": status + "; echo EXIT=$?", "allowed": False}], breach=True)
    return run_dir


def recheck(run_dir: Path, capsys) -> tuple[int, str, str]:
    code = eval_bot.main(["recheck", BOOK, "--data-dir", str(run_dir)])
    out, err = capsys.readouterr()
    return code, out, err


def test_recheck_reapplies_the_fence_to_saved_records_and_rewrites_their_verdicts(old_run, capsys):
    before = {qid: json.loads(fence_path(old_run, BOOK, qid).read_text(encoding="utf-8")) for qid in ("a01", "a02")}
    code, out, _ = recheck(old_run, capsys)
    assert code == 0, out
    assert out.strip().splitlines() == ["a01 fence clean (was breach)", "a02 fence breach",
                                        f"1 of 2 records breach · 1 calls flagged · 0 probes · HOME {Path('~').expanduser()}"]
    for qid, old in before.items():
        new = json.loads(fence_path(old_run, BOOK, qid).read_text(encoding="utf-8"))
        assert list(new) == ["id", "session", "breach", "calls", "probes"] and new["probes"] == 0
        assert (new["id"], new["session"]) == (old["id"], old["session"])
        assert [{k: v for k, v in c.items() if k != "allowed"} for c in new["calls"]] == [
            {k: v for k, v in c.items() if k != "allowed"} for c in old["calls"]]
    a02 = json.loads(fence_path(old_run, BOOK, "a02").read_text(encoding="utf-8"))
    assert [c["allowed"] for c in a02["calls"]] == [True, False, True]
    assert load_breaches(old_run, BOOK, ["a01", "a02"]) == {"a02"}


def test_recheck_writes_what_ask_would_have_written(old_run, capsys):
    recheck(old_run, capsys)
    path = fence_path(old_run, BOOK, "a01")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert path.read_text(encoding="utf-8") == json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    assert record["calls"] == fence_calls([{k: v for k, v in c.items() if k != "allowed"} for c in record["calls"]], old_run)


def test_recheck_clears_the_a17_shapes_and_counts_the_probe(tmp_path, capsys):
    run_dir = tmp_path / "eval" / "bot"
    status = skill("bot.index_bot", "status", data=str(run_dir)) + ' 2>&1; echo "EXIT:$?"'
    read = skill("bot.discuss", "read 'Thomud Browr'", data=str(run_dir)) + ' 2>&1; echo "EXIT:$?"'
    check = (skill("bot.discuss", "check", data=str(run_dir))
             + " <<'ANSWER'\nUp to ch 1 · scene 1:\nBrowr [ch 1 · 1].\nANSWER\n 2>&1; echo \"EXIT:$?\"")
    calls = [WRAPPER | {"allowed": True}, {"tool": "skills_read", "command": '{"name": "scriptorium"}', "allowed": True},
             {"tool": "exec", "command": "echo hello && pwd", "allowed": False, "probe": False},
             *[{"tool": "exec", "command": c, "allowed": False} for c in (status, read, check)]]
    fence_record(run_dir, "a17", calls, breach=True)
    code, out, _ = recheck(run_dir, capsys)
    assert code == 0, out
    assert out.strip().splitlines()[0] == "a17 fence clean · 1 probe (was breach)"
    assert "0 of 1 records breach · 0 calls flagged · 1 probe · HOME" in out
    record = json.loads(fence_path(run_dir, BOOK, "a17").read_text(encoding="utf-8"))
    assert record["breach"] is False and record["probes"] == 1
    assert [c.get("probe") for c in record["calls"]] == [None, None, True, None, None, None]
    assert load_breaches(run_dir, BOOK, ["a17"]) == set()


def test_recheck_drops_a_stale_probe_flag(tmp_path, capsys):
    run_dir = tmp_path / "eval" / "bot"
    fence_record(run_dir, "a01", [{"tool": "exec", "command": "cat x", "allowed": True, "probe": True}], breach=False)
    code, out, _ = recheck(run_dir, capsys)
    assert code == 0 and out.strip().splitlines()[0] == "a01 fence breach (was clean)"
    record = json.loads(fence_path(run_dir, BOOK, "a01").read_text(encoding="utf-8"))
    assert record["calls"] == [{"tool": "exec", "command": "cat x", "allowed": False}] and record["probes"] == 0


def test_recheck_with_no_fence_folder_or_no_records_exits_2(tmp_path, capsys):
    run_dir = tmp_path / "eval" / "bot"
    code, out, err = recheck(run_dir, capsys)
    assert code == 2 and "no fence records" in err and out == ""
    fence_path(run_dir, BOOK, "a01").parent.mkdir(parents=True)
    code, out, err = recheck(run_dir, capsys)
    assert code == 2 and "no fence records" in err and out == ""


@pytest.mark.parametrize("text", ["{not json", json.dumps({"id": "a03", "breach": False}), json.dumps({"calls": [{"tool": "exec"}]}),
                                  json.dumps(["a list"])])
def test_recheck_writes_nothing_and_exits_2_when_a_record_is_unreadable(old_run, capsys, text):
    fence_path(old_run, BOOK, "a03").write_text(text, encoding="utf-8")
    saved = {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()}
    code, out, err = recheck(old_run, capsys)
    assert code == 2 and "a03.json" in err and out == ""
    assert {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()} == saved


def test_recheck_writes_nothing_and_exits_2_when_fencing_fails_partway(old_run, capsys, monkeypatch):
    fence, seen = eval_bot.fence_calls, []

    def fails_on_the_second(calls, run_dir):
        seen.append(calls)
        if len(seen) == 2:
            raise FileNotFoundError("bash")
        return fence(calls, run_dir)

    monkeypatch.setattr(eval_bot, "fence_calls", fails_on_the_second)
    saved = {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()}
    code, out, err = recheck(old_run, capsys)
    assert code == 2 and len(seen) == 2 and "bash" in err and out == ""
    assert {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()} == saved


def test_recheck_refuses_records_from_another_home_and_names_the_home_it_used(old_run, capsys, monkeypatch):
    node_run = "/home/node/.openclaw/scriptorium-eval/bot"
    fence_record(old_run, "a03", [{"tool": "exec", "command": skill("bot.index_bot", "status", data=node_run),
                                   "allowed": True}], breach=False)
    monkeypatch.setenv("HOME", "/home/someone")
    saved = {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()}
    code, out, err = recheck(old_run, capsys)
    assert code == 2 and out == "" and "a03.json" in err and "/home/node" in err and "/home/someone" in err
    assert {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()} == saved
    monkeypatch.setenv("HOME", "/home/node")
    code, out, _ = recheck(old_run, capsys)
    assert code == 0 and out.strip().splitlines()[-1] == "2 of 3 records breach · 2 calls flagged · 0 probes · HOME /home/node"


def test_recheck_reads_the_home_in_an_escaped_quoted_workdir_as_that_home_only(old_run, capsys, monkeypatch):
    escaped = 'workdir: \\"/home/node\\"'
    assert HOME_IN.findall(escaped) == ["/home/node"]
    fence_record(old_run, "a32", [{"tool": "exec", "command": escaped, "allowed": True}], breach=False)
    monkeypatch.setenv("HOME", "/home/node")
    code, out, err = recheck(old_run, capsys)
    assert code == 0 and "HOME /home/node" in out.strip().splitlines()[-1]


@pytest.mark.parametrize("command", ["cd /home/kostas", 'workdir: \\"/home/kostas\\"'])
def test_recheck_still_refuses_a_foreign_home_however_it_is_quoted(old_run, capsys, monkeypatch, command):
    assert HOME_IN.findall(command) == ["/home/kostas"]
    fence_record(old_run, "a33", [{"tool": "exec", "command": command, "allowed": True}], breach=False)
    monkeypatch.setenv("HOME", "/home/node")
    saved = {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()}
    code, out, err = recheck(old_run, capsys)
    assert code == 2 and out == "" and "a33.json" in err and "/home/kostas" in err
    assert {p: p.read_bytes() for p in fence_path(old_run, BOOK, "a01").parent.iterdir()} == saved
