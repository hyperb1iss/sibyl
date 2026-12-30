# MCP Tools: correct_memory and cite

`correct_memory` marks a memory wrong or out of date, replaces it, hides it, or brings it back.
`cite` says which memories helped with an answer, or misled it.

## correct_memory {#memory-corrections}

```json
{
  "name": "correct_memory",
  "arguments": {
    "action": "stale",
    "memory_id": "2940ed5c-7a92-4b1e-aa8e-ea0977972510",
    "reason": "We moved to tokens"
  }
}
```

```typescript
interface CorrectMemoryInput {
  action: string; // From the table below
  memory_id: string; // The raw memory's ID
  reason: string;
  revised_content?: string; // The whole new text
  other_memory_id?: string; // The raw memory's ID of the one that counts instead
  expected_revision?: number; // Refused if the memory has changed since that revision
  idempotency_key?: string; // Send the same one when you retry
}
```

`memory_id` is the **raw memory** ID, which `remember` returns as `raw_memory_id`, and `context` and
`search` as `metadata.raw_memory_id`. Here and in `other_memory_id`, `raw_memory:<uuid>` works as
well. [The REST page](./rest-memory.md#correct-a-memory) says what each action does and who may do
it:

| `action`                                                       | Also needs        |
| -------------------------------------------------------------- | ----------------- |
| `stale`, `wrong`, `hide`, `mark_sensitive`, `redact`, `delete` | -                 |
| `restore`                                                      | -                 |
| `superseded`, `duplicate`                                      | `other_memory_id` |
| `revise`                                                       | `revised_content` |

An `idempotency_key` has up to 255 characters. A refused call is not kept, except for a `restore`
that found nothing hidden: its retry never brings back what somebody has hidden since.

After a `revise`, the memory is found by its new text and under the same ID. An entry with a text or
readers of its own stays as it is and hidden, and so do copies that were promoted or shared.
`data.outdated_entity_ids` lists the ones you may read, and `message` says what to do. No MCP tool
shares a memory, so it names the fields for
[`POST /api/memory/share`](./rest-memory.md#share-memories). For the memory's own entry they are
filled in with the scope and the key of the memory. For copies, a person decides who can read the
new text, and names `target_scope` and `target_scope_key`.

`restore` brings back a memory that a correction hid, and never changes its text. Copies that were
promoted or shared stay hidden until somebody shares the memory again. To undo a `revise`, `revise`
again with the old text. If no correction hides the memory, `restore` changes nothing and returns
`success: false`, with `nothing_to_restore` in `data.reason`. When search leaves such a memory out,
a newer entry may have replaced it.

A refused correction returns `success: false`, with the reason in `message`. A correction that
changed the memory, but could not change every entry made from it, returns `success: false` too,
with `data.applied` and `data.partially_applied` both `true`. Those entries can still turn up in
search, or be missing from it after a `restore` or a `revise`. The server finishes the correction by
itself, usually within a minute, and tries again every ten minutes if that fails. An entry that you
may not change stays as it is. To see the effect before you apply it, use the preview over REST.

### Errors

`success: false` comes with one of these in `message`:

| Message                                          | What to do                                                      |
| ------------------------------------------------ | --------------------------------------------------------------- |
| `Memory correction denied: ...`                  | The rest of the message is the reason                           |
| `Revision conflict for ...: expected 1, found 2` | Read the memory again, and send the new revision if still right |
| `... is locked by another writer; retry shortly` | Retry with the same `idempotency_key`                           |

The others come back as [errors](./index.md#errors-over-mcp), without `success`:

| Reason                            | What to do                                             |
| --------------------------------- | ------------------------------------------------------ |
| `Nothing was done: ... needs ...` | Add it                                                 |
| `Entity not found: <id>`          | No memory has this `memory_id`, or you may not read it |
| `organization_write_forbidden`    | You are a viewer in this organization                  |

## cite

```json
{
  "name": "cite",
  "arguments": {
    "memory_ids": ["decision_1f7b35da8d5d", "2940ed5c-7a92-4b1e-aa8e-ea0977972510"]
  }
}
```

```typescript
interface CiteInput {
  memory_ids: string[]; // 1 to 100: the `id` that context or search gave, or a `raw_memory_id`
  misled?: boolean; // True if they led you wrong. Default: false
}

interface CiteResult {
  success: boolean; // false when none was marked
  message: string; // "2 of 3 marked as helpful."
  not_marked: Record<string, string>; // ID, and why not
}
```

Sibyl ranks helpful memories higher later, and misleading ones lower. Name only the ones that you
used. `reflect` and `change_task` with `complete` take the same IDs as `cited_ids`.

An ID that Sibyl cannot find is not an error, and neither is one you may not read. Both are in
`not_marked` with the same words, and neither is counted.
