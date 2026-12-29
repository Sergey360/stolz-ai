"""Shared serialization and the tool-free GigaCode invocation contract."""

import json

FLAGS = ["--safe-mode", "--approval-mode", "plan"]
# The CLI's safe mode disables extensions, but still offers native tools.
# Exclude them before inference, without changing user or system settings.
EXCLUDED = """
read_mcp_resource task_stop list_directory cron_create cron_list cron_delete
create_sub_session get_goal update_goal tool_call agent skill grep_search glob
run_shell_command enter_worktree exit_worktree web_fetch loop_wakeup workflow
monitor list_agents send_message tool_search read_file zoom_image record_artifact
report_findings write_file replace edit_file apply_patch shell execute_command
write_todos web_search ask_user_question edit
""".split()
MAX_REPLY = 350_000


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
