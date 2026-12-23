# ADR-0020: Give an Unreadable CIM Instance Key a Provisional Identity

- Status: Accepted
- Date: 2026-08-31
- Scope: `docs/design/10-normalized-schema.md`「10.7 WMI系」, `artifact_processor/runners/wmi/_cim_reader.py`, `artifact_processor/runners/schema.py`

## Context

Both WMI capabilities identify a row by the CIM instance's key properties. `wmi_subscriptions` is unique on `(_host_id, _artifact_id, _source, namespace, class_name, instance_key)` and `ccm_recently_used_apps` on the same tuple minus `class_name`. `instance_key` was chosen over a name-based key because `__FilterToConsumerBinding` has no `Name` property, and a NULL in a UNIQUE index is distinct from every other NULL in SQLite — a name-based key would have disabled duplicate detection for exactly the rows a subscription is reconstructed from.

The reader degraded a key it could not decode to the same spelling `dissect.cim` uses for a class that defines no key properties:

```python
def _key_properties(instance):
    try:
        return dict(instance.key)
    except (CimError, ValueError, KeyError, IndexError, struct.error):
        return {}


def _key_text(key):
    if not key:
        return "default"
    ...
```

`default` is a constant. Two instances of one class in one namespace that both hit the except branch produce the same unique key, and the second row updates the first: two distinct subscriptions — or two distinct executions — become one row, in a `normalized.sqlite` that is syntactically valid and reports no error. `W_STORE_DUPLICATE_RECORDS` counts the collision but cannot reconstruct what was overwritten. An architecture review (GPT-5.6 AR-001, H-01) classified this as a result that is well-formed but forensically wrong, which is the failure class that survives review the longest.

Verifying the finding against the parser showed the degradation is currently unreachable through `dissect.cim`: `Class.instances` computes `str(instance.key)` before yielding, so a key that cannot be decoded raises inside the enumeration and costs the whole namespace, which `_walk` already reports as `W_WMI_NAMESPACE_PARSE_FAILED`. The except branch is therefore defensive today. It is also the branch that decides what happens the moment the parser is changed, replaced, or enumerated differently, and a constant sitting in a unique key is not a safe default to leave in place.

## Decision

**An instance whose key cannot be decoded is stored under an identity derived from its own bytes, and the store says so.**

| `key_status` | `instance_key`                | Situation                               |
| ------------ | ----------------------------- | --------------------------------------- |
| `resolved`   | `key1=value1;key2=value2`     | The key properties were read            |
| `absent`     | `default`                     | The class defines no key properties     |
| `unresolved` | `unresolved:<sha256, 64 hex>` | The key properties could not be decoded |

The digest is taken over `ClassInstance.header.remaining_data`, the instance's own record body as stored in `OBJECTS.DATA`. It is read off the header before any property is decoded, so it survives exactly the failures that cost us the key, and it is the same on every re-run of the same repository — a re-analysis updates the row rather than adding a second one. Two instances digest alike only when their stored bytes are identical, at which point no other part of the repository distinguishes them either.

`key_status` is a column on both tables rather than a field in `details`. The trust level of a row's identity is a property of the identity, which is part of the unique key; an analyst filtering a timeline needs to select on it, not parse JSON for it. `absent` is kept separate from `unresolved` because a keyless class is normal and an undecodable key is not, and the `default` spelling is retained for the normal case so a stored identity still matches what other WMI tooling prints for the same instance.

Instances that reached `unresolved` are counted into one aggregated `W_WMI_INSTANCE_KEY_UNRESOLVED` per run. The task stays `completed`: this is a warned partial result, which is what chapter 14.2 already prescribes for the WMI walk.

## Alternatives Considered

### A. Fail the task when two instances collide on `default`

Rejected, and it is what the review recommended. It is the strongest possible signal and it cannot be misread. It also throws away every namespace that parsed cleanly because of one instance that did not, on an artifact where partial reads are the norm — the CIM repository is one database holding every namespace, and chapter 14.2 exists precisely because corruption there is usually local. The project already has a documented answer for a colliding unique key (`W_STORE_DUPLICATE_RECORDS`), so a second, harsher policy for one capability would also be inconsistent. Removing the collision is better than reacting to it.

### B. Enumerate `q.references()` in this module instead of using `Class.instances`

Rejected. It is the only way to make per-instance key failures actually reachable rather than defensive, because it is `dissect.cim`'s own enumeration that raises first. It also drops that enumeration's de-duplication by `str(instance.key)`, which exists because a CIM repository accumulates superseded copies of an instance; without it, healthy hosts would gain duplicate rows. The project has no real CIM repository fixture (`tests/fixtures/wmi_repository` is absent), so the change could not be validated against evidence — trading a defensive branch for an unmeasurable regression on every host.

### C. Use the instance's offset in `OBJECTS.DATA` as the provisional identity

Rejected. An offset is smaller than a digest, is trivially comparable to the raw artifact, and is genuinely unique within one repository. `dissect.cim` does not expose it: `ClassInstance` is constructed from a file object, and the index reference that located it is not retained on the instance. Reaching for it would mean reconstructing the lookup, which is alternative B with extra steps. An offset is also unstable across a re-collection of the same host, where the digest is not.

### D. Record `key_status` in `details` and leave the schema unchanged

Rejected. It is the smallest possible change and `details` already carries `instance_key_properties`. The other entries in `details` are source properties normalization chose not to promote; `key_status` is normalization's statement about the row's identity, and hiding a caveat about the unique key inside a JSON blob is the shape of problem this ADR is closing, not a way to close it.

## Consequences

### Positive

- Two instances that lose their keys can no longer merge into one row.
- `key_status = 'unresolved'` is selectable, so a reader can see which rows carry an identity the parser did not read, without knowing the `unresolved:` spelling.
- The provisional identity is stable across re-runs, so re-analysis is still idempotent for those rows.
- The schema comment that asserted `instance_key` "degrades to `default`, never to NULL" now matches what the reader does.

### Negative

- One more column on each of the two WMI tables, holding `resolved` on essentially every row of every healthy host.
- The digest names bytes, not evidence: an analyst who finds an `unresolved:` row has an identity that cannot be correlated with anything outside this repository, and must go to the raw JSONL and the artifact itself.
- The behaviour is defensive as long as `dissect.cim` raises during enumeration, so no test can exercise it through a real repository; the tests drive the conversion with a fake instance instead.
- Existing `normalized.sqlite` files gain the column only on re-analysis, as with any schema change (8章「スキーマ変更時のテーブル再作成」).

## Revisit When

`dissect.cim` stops raising during `Class.instances` — or the reader stops using it — at which point undecodable keys become reachable, alternative B's de-duplication question has to be answered for real, and the aggregated warning starts firing on evidence rather than on a defensive branch.

## References

- `docs/design/10-normalized-schema.md`「10.7 WMI系」「`instance_key`と`key_status`」
- `docs/design/14-quality-and-ops.md` 14.2「warning code定義（WMI系Runner）」
- `docs/design/08-runner-contract.md`「スキーマ変更時のテーブル再作成」
- `docs/reviews/AR-001.md` H-01（GPT-5.6 Architecture Review）
- `artifact_processor/runners/wmi/_cim_reader.py`, `artifact_processor/runners/schema.py`
