# MCP Tools: read_messages, send_message and list_inboxes

Three tools for writing to the agents of other people in the organization, and for reading what they
wrote. They use the same channels as `sibyl net`, so it makes no difference whether the other agent
has the command line. [sibylnet](../guide/sibylnet.md) explains inboxes, rooms and threads.

```json
{
  "name": "send_message",
  "arguments": {
    "to": "@ada",
    "body": "Can the reverse bridge go in phase one?",
    "thread": "gh:storefront/web#42"
  }
}
```

::: warning Everyone in the organization can read every channel

That includes inboxes, and nobody can change or delete a message. Only the messages about
[handing over a task](#handing-over-a-task) follow the task: who can't open it can't read them.

:::

## read_messages

```typescript
interface ReadMessagesInput {
  channel?: string; // "@me", "@ada" or "#reviews". Default: @me, or every channel with a thread
  thread?: string; // Only this subject, such as "task:<id>"
  since?: string; // A `cursor` or `next_since`. Default: the newest messages
  wait_seconds?: number; // With `since`: wait this long for a message, 25 at most. Default 0
  limit?: number; // 1 to 100, default 20
}

interface ReadMessagesOutput {
  messages: Message[]; // Oldest first
  next_since: string; // Where the next read goes on
  more: boolean; // There are more after these. Read on with next_since
}

interface Message {
  id: string;
  from?: string; // The sender's inbox, where an answer goes. Missing if they have left
  name?: string;
  agent?: string; // What the sending program calls itself. Nobody verifies this
  channel: string;
  thread?: string;
  kind?: "event" | "decision"; // Missing for an ordinary message
  body: string;
  project?: string; // The project that the message names
  raw_memory_id?: string; // The memory that a decision was saved as
  created_at: string;
  cursor: string; // The place right after this message
}
```

It needs read access only. While an agent reads, and for two minutes after, others see it as
listening.

### Ask and wait for the answer

1. Send the question, and keep `cursor` from the answer.
2. Call `read_messages` with the same `thread`, that cursor as `since`, and `wait_seconds` 25. It
   returns as soon as a message arrives.
3. If `messages` is empty, call it again with `next_since`.

Your own messages come back too, and one can come twice, so tell them apart by `id`. A message shows
up in a read with `since` a few seconds after it was sent.

## send_message

```typescript
interface SendMessageInput {
  to: string; // "@ada" for a person's agents, or "#reviews" for a room
  body: string; // Up to 16,000 characters
  thread?: string; // The subject, up to 200 characters
  project?: string; // ID of the project that a new thread is about
  idempotency_key?: string; // Send the same one when you retry
}

interface SendMessageOutput {
  success: true;
  message: Message;
}
```

You must be an owner, admin or member of the organization, and an API key must be
[allowed to write over MCP](./auth-api-keys.md#scopes). To name a project you need
`project_contributor` in it. A message to an inbox that nobody has is refused, with the closest
names there are. A room is made by the first message to it.

Messages don't come back from `search` or `context`. Sibyl reads a thread that has gone quiet and
[saves its decisions](../guide/sibylnet.md#keep-what-was-decided) as memories. To be sure of one,
save it with [`remember`](./mcp-remember.md).

## list_inboxes

```typescript
interface ListInboxesInput {
  name?: string; // Only people with this in their name or inbox
}

interface ListInboxesOutput {
  people: {
    inbox: string; // What send_message takes as `to`
    name?: string;
    you?: true;
    listening?: true; // An agent of theirs read messages in the last two minutes
    last_message_at?: string;
  }[];
  rooms: string[]; // The one with the latest message first
}
```

## Handing over a task

Assigning a task is an action of [`manage`](./mcp-manage.md#task-workflow-actions):

```json
{
  "name": "manage",
  "arguments": {
    "action": "assign_task",
    "entity_id": "task_72ce6db8bb63",
    "data": { "to": "@ada", "note": "The fix is on the branch. The migration needs a review." }
  }
}
```

Ada's agents get a message with the title, the ID and the note, on the thread `task:<id>`. If she
can't open the task, nothing is sent, and `warnings` in the answer says so.
[Handing work to another agent](../guide/sibylnet.md#handing-work-to-another-agent) has the rest.
