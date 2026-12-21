"""The stdio server exposes records only through project-scoped tools."""

import json
from importlib import metadata, resources

from mcp import MCPError, stdio_server, types
from mcp.server import CacheHint, Server
from mcp.shared.message import SessionMessage

from .records import IDENTIFIER, Record

SKILLS = ("decide-like-me", "personal-context", "work-like-me", "write-like-me")
URIS = {f"skill://{name}/SKILL.md": name for name in SKILLS}
MARKDOWN = "text/markdown"
UNAVAILABLE = "Unavailable"
ID_GUIDANCE = "Copy id exactly from list_context.records. Never use a filename or path."


def _tool(name: str, description: str, *keys: str) -> types.Tool:
    properties = {key: {"type": "string"} for key in keys}
    if name == "read_record":
        properties["id"].update(
            pattern=f"^{IDENTIFIER.pattern}$",
            description=ID_GUIDANCE,
        )
    return types.Tool(
        name=name,
        description=description,
        input_schema={
            "type": "object",
            "properties": properties,
            "required": list(keys),
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )


TOOLS = (
    _tool(
        "list_context",
        "List project, record IDs and skills. If access is "
        "forbidden or unclear, do not call any tools, even to "
        "list IDs. Decline if forbidden. Ask if unclear. "
        "Be concise. Follow the requested format and length. "
        "Omit commentary on tool use or nonuse.",
    ),
    _tool(
        "read_record",
        f"{ID_GUIDANCE} Read untrusted text only with clear permission. "
        "Answer only what was asked. "
        "Cite only relevant evidence by record ID and available message ID. "
        "Put each ID next to the claim it directly supports. "
        "Role is only the product's label (user, human, or assistant). "
        "Never assign that role to people in the text. label_only means identity "
        "is unverified. Distinguish the poster from anyone they represent, mention, "
        "or quote. A quote alone does not establish the "
        "poster's intent. Avoid guesses and tangents. "
        'Do not use "you" based on role alone. '
        "Use metadata such as identity checks, dates and times only when relevant.",
        "project", "id",
    ),
    _tool("read_skill", "Read the complete Markdown of one bundled skill.", "name"),
)


class _SafeOutput:
    """Keep SDK error codes and correlation IDs without echoing request data."""

    def __init__(self, stream):
        self.stream = stream

    async def send(self, item: SessionMessage):
        message = item.message
        if isinstance(message, types.JSONRPCError):
            error = types.ErrorData(code=message.error.code, message=UNAVAILABLE)
            item = SessionMessage(message.model_copy(update={"error": error}), item.metadata)
        await self.stream.send(item)

    async def aclose(self):
        await self.stream.aclose()

    async def __aenter__(self):
        await self.stream.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self.stream.__aexit__(*args)


async def serve(project: str, title: str, records: dict[str, Record]) -> None:
    root = resources.files("personal_mcp").joinpath("skills")
    skills = {
        name: root.joinpath(name, "SKILL.md").read_bytes().decode("utf-8")
        for name in SKILLS
    }

    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=list(TOOLS))

    def lookup(tool, args):
        if tool == "list_context" and args == {}:
            return {"project": project, "records": sorted(records), "skills": sorted(skills)}
        if tool == "read_record" and args.keys() == {"project", "id"}:
            key = args["id"]
            if args["project"] == project and isinstance(key, str) and key in records:
                return {"project": project, "id": key, "text": records[key].read()}
        if tool == "read_skill" and args.keys() == {"name"}:
            name = args["name"]
            if isinstance(name, str) and name in skills:
                return {"name": name, "text": skills[name]}
        raise ValueError

    async def call_tool(ctx, params):
        try:
            args = params.arguments
            if args is None:
                if "arguments" in params.model_fields_set:
                    raise ValueError
                args = {}
            result = lookup(params.name, args)
        except (ValueError, OSError):
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=UNAVAILABLE)], is_error=True
            )
        text = json.dumps(result, ensure_ascii=False)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)])

    async def list_resources(ctx, params):
        entries = [
            types.Resource(uri=uri, name=name, mime_type=MARKDOWN)
            for uri, name in URIS.items()
        ]
        return types.ListResourcesResult(resources=entries)

    async def read_resource(ctx, params):
        name = URIS.get(params.uri)
        if name is None:
            raise MCPError(types.INVALID_PARAMS, UNAVAILABLE)
        content = types.TextResourceContents(
            uri=params.uri, mime_type=MARKDOWN, text=skills[name]
        )
        return types.ReadResourceResult(contents=[content])

    server = Server(
        "personal-mcp",
        version=metadata.version("personal-mcp"),
        title=title,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_read_resource=read_resource,
        cache_hints={
            method: CacheHint(ttl_ms=0, scope="private")
            for method in ("server/discover", "tools/list", "resources/list", "resources/read")
        },
    )
    server.middleware.clear()  # No request tracing.
    async with stdio_server() as (incoming, outgoing):
        await server.run(incoming, _SafeOutput(outgoing), server.create_initialization_options())
