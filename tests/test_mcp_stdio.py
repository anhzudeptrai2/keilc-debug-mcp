"""Chạy server thật qua stdio bằng client MCP, backend giả (KDM_FAKE_BACKEND)."""

import asyncio
import json
import os
import sys
from pathlib import Path

import mcp.types as types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from conftest import make_project, target_spec

SRC = Path(__file__).resolve().parents[1] / "src"


async def scenario(root: Path, spec_path: Path):
    env = {**os.environ, "KDM_FAKE_BACKEND": str(spec_path), "PYTHONPATH": str(SRC),
           "PYTHONIOENCODING": "utf-8"}
    env.pop("KDM_PROJECT", None)
    parameters = StdioServerParameters(command=sys.executable, args=["-m", "kdm.server"],
                                       env=env, cwd=str(root))
    notifications = []

    async def on_message(message):
        if isinstance(message, types.ServerNotification):
            notifications.append(type(message.root).__name__)

    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write, message_handler=on_message) as session:
            init = await session.initialize()
            assert init.capabilities.tools.listChanged is True
            assert init.serverInfo.name == "kdm"

            async def call(name, arguments):
                result = await session.call_tool(name, arguments)
                assert not result.isError, result.content
                return json.loads(result.content[0].text)

            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert len(tools) == 16 and "halt" not in tools
            schema = tools["read_vars"].inputSchema
            assert schema["required"] == ["exprs"] and "ctx" not in schema["properties"]
            assert set(tools["read_registers"].inputSchema["properties"]) == {"set"}

            status = await call("kdm_status", {})
            assert status["connected"] and status["firmware_match"] is True
            values = await call("read_vars", {"exprs": ["g_motor.duty"]})
            assert values["values"]["g_motor.duty"]["value"] == 500
            assert (await call("read_registers", {"set": "fault"}))["fault"]["CFSR"]
            blocked = await call("read_periph", {"names": ["USART1.DR"]})
            assert blocked["error"]["code"] == "READ_SIDE_EFFECT"
            stack = await call("call_stack", {"locals": True})
            assert stack["error"]["code"] == "TARGET_RUNNING"

            resources = {str(r.uri) for r in (await session.list_resources()).resources}
            assert resources == {"kdm://profile", "kdm://watch", "kdm://journal"}
            profile = await session.read_resource("kdm://profile")
            assert "schema_version = 2" in profile.contents[0].text
            prompt = await session.get_prompt("debug_session")
            assert "diagnose_fault" in prompt.messages[0].content.text

            # Người dùng bật mức write + build: danh sách tool đổi và client được báo.
            path = root / ".kdm" / "profile.toml"
            text = path.read_text(encoding="utf-8").replace('level = "read"', 'level = "write"')
            text = text.replace("[safety]", '[safety]\nallow_build = true\n'
                                'halt_warning = "motor quay"\n'
                                'write_regions = ["0x20000000-0x20000FFF"]')
            path.write_text(text, encoding="utf-8")
            await call("kdm_status", {})
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert len(tools) == 27
            assert "motor quay" in tools["halt"].description
            assert {"reason"} <= set(tools["test_step"].inputSchema["required"])
            assert "writes" in tools["test_step"].inputSchema["properties"]
            assert "estop" in tools and "reason" in tools["estop"].inputSchema["required"]
            assert "reason" in tools["halt"].inputSchema["required"]
            assert "ToolListChangedNotification" in notifications
            assert (await call("halt", {"reason": "kiểm tra"}))["state"] == "halted"
            written = await call("write_memory", {"addr": "0x20000200", "bytes": "01020304",
                                                  "reason": "thử ghi"})
            assert written["new"] == "01020304"
            written = await call("write_var", {"expr": "g_motor.duty", "value": 7,
                                               "reason": "thử ghi"})
            assert written["new_value"] == 7 and written["verified"] is True
            listed = await call("breakpoint", {"action": "set", "kind": "write",
                                               "expr": "g_motor.duty", "reason": "tìm lỗi"})
            number = listed["breakpoint"]["id"]
            cleared = await call("breakpoint", {"action": "clear", "id": number,
                                                "reason": "dọn dẹp"})
            assert cleared["cleared"] == [number]


def test_server_over_stdio(tmp_path):
    root = make_project(tmp_path / "dự án có dấu cách")
    spec_path = tmp_path / "target.json"
    spec_path.write_text(json.dumps(target_spec(root)), encoding="utf-8")
    asyncio.run(asyncio.wait_for(scenario(root, spec_path), timeout=90))
