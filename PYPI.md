# mcpshimkit

Turn an exported MCP tool catalog into standalone Python commands. Get help for
each tool on demand, replay saved responses offline or call a trusted local
stdio server. Requires Python 3.11+ and has no third-party runtime dependencies.

## Try it offline

Save this example as `tools.json`.

```json
{"tools":[{"name":"greet","description":"Greet someone","inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}}]}
```

Run these commands in a directory where `compiled` does not yet exist.

```sh
mcpshimkit audit tools.json --json
mcpshimkit compile tools.json --out compiled --emit-skill
python compiled/bin/greet.py --help
```

The generated `SKILL.md` lists available commands. Token counts are estimates
based on character counts. Only use `--stdio-cmd` with programs you trust.

[Full examples](https://github.com/LeeJUNhao791/mcpshimkit#readme) ·
[Chinese guide](https://github.com/LeeJUNhao791/mcpshimkit/blob/main/README.zh-CN.md) ·
[Source releases](https://github.com/LeeJUNhao791/mcpshimkit/releases)
