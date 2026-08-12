from local_tool_assist_mcp.backend_api import (
    create_session,
    scan_directory,
    validate_manifest,
    read_report,
    compile_handoff_report,
)

target = r"C:\Users\jakem\Documents\New project\backend\python-daemon\orchestrator"

start = create_session(
    objective="Small backend Tool Assist integration smoke test",
    target_repo=target,
    profile="safe",
)
print("START:", start)

session_path = start["artifacts"]["session_path"]

filemap = scan_directory(session_path, profile="safe")
print("FILEMAP:", filemap)

validate = validate_manifest(session_path)
print("VALIDATE:", validate)

if filemap.get("ok"):
    report = read_report(session_path, "manifest_csv", max_chars=2000)
    print("READ_REPORT:", report)

handoff = compile_handoff_report(session_path)
print("HANDOFF:", handoff)
