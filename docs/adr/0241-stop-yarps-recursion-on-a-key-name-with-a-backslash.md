# ADR-0241: Stop yarp's Recursion on a Key Name with a Backslash, and Treat Such a Hive's Key Times as Unreadable

- Status: Accepted
- Date: 2026-12-06
- Scope: `artifact_processor/core/yarp_key_names.py`, `artifact_processor/mcp/registry_key_times.py`, `artifact_processor/core/windows_dpapi.py`, the modules that read hives with yarp

## Context

A registry key name cannot hold `\` in a hive Windows writes, but a damaged or crafted hive can hold one. yarp (1.0.33) rejects such a name: `RegistryKey.name()` raises `WalkException` (a `RegistryException`). To word the exception it calls `self.path()`, which calls `self.name()` again, so the call never ends and Python raises `RecursionError` instead (`yarp/Registry.py`, `name()` and `path()`). yarp's own `naive` mode raises the same exception without the path.

Every reader of a hive with yarp handles `RegistryException` as a damaged hive or key, but none handles `RecursionError`. `query_registry_adhoc` reads key times with yarp (ADR-0197). A search with hits, a ranged search and `written_keys` on a hive with such a key then fail as an unexpected error (`E_INTERNAL`), and no other hive's rows are returned. RECmd reads the same hive and prints the name as it is.

The user decided on 2026-12-06 to fix the recursion, to treat such a hive as one whose key times cannot be read, as `W_REGISTRY_KEY_TIMES_UNREADABLE` and `key_times_unread_hives` already say, and to return the other hives' results.

## Decision

1. **yarp's `RegistryKey.name()` is replaced, on import of one module, by one that raises without building the path.** The name is decoded as yarp decodes it. A name with `\` raises `InvalidKeyNameError`, a subclass of yarp's `WalkException` that names the key cell's offset rather than the path. Every module that reads hives with yarp imports that module, so every caller sees a `RegistryException`, which it already handles.
2. **In `query_registry_adhoc`, a key name yarp rejects on its walk makes the whole hive's key times unreadable.** yarp reads a name only when it lists the key's parent: a search lists the keys on the way to its hits, and `written_keys` lists every key. yarp's tree then differs from the one RECmd read, and times read from it may belong to another key (the reasoning of ADR-0197 for a hive yarp cannot open). The hive is named in `key_times_unread_hives` with `W_REGISTRY_KEY_TIMES_UNREADABLE`. As for a hive yarp cannot open, a search without a range returns its lines whole (`raw`), and a ranged search and `written_keys` return none of its rows. The other hives are answered as before. A subkey list that cannot be read for another reason (a damaged cell) keeps its narrower rule: only the lines below it are returned whole.
3. **The other readers handle it as any other yarp error.**
   - `ShellBagRunner`, the host values of ADR-0075 and `input_ref` of a registry value already catch a `RegistryException` around their whole walk, and keep their handling.
   - The DPAPI search for the `DPAPI_SYSTEM` secret (`system_credentials`) catches it only while it opens SYSTEM and SECURITY. Its walk of their keys now catches a yarp error too, and gives no secret, as a hive it cannot open does: the browser decryption then derives no SYSTEM master keys from the hives, and still uses the SYSTEM master keys given in the secrets file (ADR-0120, ADR-0128). Before, an exception in that walk would have stopped the run.

## Alternatives Considered

### Catch `RecursionError` where yarp is called

Rejected. Each call would run a thousand frames deep before failing, and catching `RecursionError` would also hide a recursion that is a real fault in our own code.

### Fork yarp, or wait for a fix upstream

Rejected for now. A fork is one more dependency to keep in step for a three-line fix, and waiting leaves the failure in place.

### Keep the narrower rule of a damaged subkey list

Rejected by the user. Only the lines below the key that holds the name would lose their times, but yarp then reads a tree that differs from RECmd's, which ADR-0197 does not accept for times.

## Consequences

- A hive with such a key no longer fails `query_registry_adhoc` or the runners that read it with yarp.
- The replacement depends on yarp's internals (`key_node.get_key_name()`, `get_flags()`, `registry_file.baseblock.effective_version`). A test checks that the module still applies to the installed yarp, and the fix is removed when yarp no longer recurses.

## Revisit When

- yarp releases a version whose `name()` does not call `path()`.

## References

- ADR-0197, ADR-0198
- `docs/mcp/06-evidence-access.md`「キーの最終書き込み時刻で絞る」
- `docs/design/14-quality-and-ops.md`「14.84 yarpが拒むキーの名前のテスト方針」
