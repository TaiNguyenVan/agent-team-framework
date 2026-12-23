"""A tiny MCP server over stdio for the tests (not a real MCP server)."""
import json
import os
import sys


TOOLS = [
    {"name": "echo", "description": "Echo the text back.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "write_note", "description": "Write a note file in the working folder.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "fail", "description": "Always reports an error.", "inputSchema": {"type": "object"}},
    {"name": "env", "description": "Return an environment variable.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}}},
]


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main():
    print("fake MCP server starting", file=sys.stderr, flush=True)
    sys.stdout.write("this line is not JSON\n")
    sys.stdout.flush()
    for line in sys.stdin:
        message = json.loads(line)
        method, mid = message.get("method"), message.get("id")
        if mid is None:
            continue
        params = message.get("params") or {}
        if method == "initialize":
            # Ask the client something first: it should answer and carry on.
            send({"jsonrpc": "2.0", "id": "s1", "method": "ping"})
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"}}})
        elif method == "tools/list":
            if params.get("cursor") == "page2":
                send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS[2:]}})
            else:
                send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS[:2], "nextCursor": "page2"}})
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            if name == "echo":
                result = {"content": [{"type": "text", "text": "echo: " + str(args.get("text"))}]}
            elif name == "write_note":
                with open("note.txt", "w", encoding="utf-8") as handle:
                    handle.write(str(args.get("text")))
                result = {"content": [{"type": "text", "text": "wrote note.txt"}, {"type": "image", "data": "x"}]}
            elif name == "env":
                result = {"content": [{"type": "text", "text": os.environ.get(args.get("name", ""), "(unset)")}]}
            elif name == "crash":
                sys.exit(3)
            else:
                result = {"content": [{"type": "text", "text": "it broke"}], "isError": True}
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no such method"}})


if __name__ == "__main__":
    main()
