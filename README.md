# holotheca-spec

The single source of truth for Holotheca's C ABI and on-disk schemas.

## Contents

- `include/holotheca/plugin.h` — plugin ABI v1 (stable C contract)
- `schema/plugin-manifest-v1.json` — plugin manifest JSON Schema

## Rules

- ABI changes are versioned (`HOLOTHECA_PLUGIN_ABI`); breaking changes bump it.
- No Rust/Zig/C++ types cross the ABI. Only C types, pointers and lengths.
- Plugins export `holotheca_plugin_abi_version`, `holotheca_plugin_describe`
  and `holotheca_plugin_query`.

## License

Code and headers: Apache-2.0 (`LICENSE-APACHE`).
Specification prose and schemas: CC BY 4.0.
