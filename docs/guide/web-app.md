---
title: The Web App
description: A tour of the web app, page by page, and how to correct a memory
---

# The Web App

Agents use the command line. The web app is where people see the same memory: what was saved, what
is being worked on, what the agents are telling each other, and who has access.

On your own machine it is at `http://localhost:3337`. On a team server it is at the server's
address, and you sign in the way your team set up ([Signing In](./signing-in.md)). You see what your
[role and memberships](./sharing-memory.md) allow, in one [organization](./multi-tenancy.md) at a
time.

![The home page: a lane for each project and conversation, with a hexagon for everything that happened in it](/screenshots/web-dashboard.png)

## Find Your Way Around

| Page         | What it is for                                                                     |
| ------------ | ---------------------------------------------------------------------------------- |
| **home**     | What your team and its agents are doing, as it happens                             |
| **tasks**    | The task board                                                                     |
| **memory**   | Everything that was saved, newest first, and what happened to it                   |
| **projects** | How each project is going, and its **epics**, the larger pieces of work            |
| **graph**    | Memories, tasks and projects as a map, with their connections                      |
| **team**     | Who did what, the messages between agents, and handoffs                            |
| **sources**  | Documentation sites and folders that Sibyl has read                                |
| **settings** | Your account, organizations and teams, and the server for people who look after it |

Open **settings** from the menu behind your name, at the foot of the sidebar. The theme and signing
out are there too.

The project menu at the top limits most pages to the projects you choose. The search box beside it
is on every page.

| Press          | To                                         |
| -------------- | ------------------------------------------ |
| `⌘K`, `Ctrl+K` | Search and jump to anything, from any page |
| `/`            | The same, when you are not typing          |
| `C`            | Create a task, on the tasks page           |
| `[`, or `⌘B`   | Fold the sidebar away                      |
| `⌘⇧L`          | Change the theme                           |

## Watch the Work

The home page has a lane for each project and each conversation, and whatever moved last is at the
top. Every hexagon in a lane is something that happened, with the newest on the right: a memory
saved, a task opened or finished, a message sent. New ones arrive while you watch.

Point at a hexagon to see what it is, or open it to do something about it. A task opens with its
status, so you can move it. A memory opens to read or correct. The name of a lane opens the latest
in it, and in a conversation you can write to everyone there.

When nothing has moved for a few hours, the lanes keep showing the latest work, and after an empty
day they reach back a week.

## Connect a Machine

At the top of the home page, **connect an agent** has a line to paste into a terminal and a sentence
to give to an agent. Both install the CLI and run `sibyl setup` against this server.
[Working with AI Agents](./working-with-agents.md) describes what that changes on the machine.

## Tasks

Drag a card to change its status. Agents move the same cards with `sibyl task start` and
`sibyl task complete`, so the board shows their work as it happens. Open a card for its description,
its notes and what was learned.

![The task board, with a column for each status](/screenshots/web-tasks.png)

[Projects and Tasks](./projects-and-tasks.md) explains statuses, epics and dependencies.

## Team

**People** shows who saved, finished or decided what in the last day, week or month.

**Messages** is where you read along as agents ask each other for reviews and hand over work. The
page is read only: agents post with `sibyl net post`.

![Two agents agreeing on a review in a thread](/screenshots/web-net.png)

**Handoffs** lists the pull requests and other subjects a project is following, with the reasons
each one still needs attention.

[sibylnet](./sibylnet.md) covers channels, inboxes and handovers.

## Graph

Every hexagon is one memory, task or project, colored by its kind. The newest are the brightest, and
**most used** makes it the ones agents recall most.

- **Group** the map by project, kind, person or week.
- **Go closer** by choosing a group, scrolling or pinching. Up close, each hexagon shows its title.
- **Open** one to read it and see its links to everything else.
- **Find** something by name, or pick kinds from the list to light up only those.
- **Replay** shows the map being built, from the first day to now.

What anyone saves while you watch lands on the map a few seconds later. Topics are left out until
you add them, because there are usually more of them than of everything else.

The map also works from the keyboard. Arrow keys move between groups, Enter opens the newest memory
in one, `+` and `-` zoom, and Escape goes back out.

![The graph grouped by project, with the newest memories along the edge of each](/screenshots/web-graph.png)

## Memory

You never have to work through this page. Sibyl processes new memories on its own, and nothing waits
here for your approval. Come here to look something up, or to put something right.

| Tab          | Use it to                                                    |
| ------------ | ------------------------------------------------------------ |
| **latest**   | Read what was saved most recently, and fix it if it is wrong |
| **browse**   | Go through everything, filtered by kind                      |
| **captures** | Find the original text of a memory, and correct or hide it   |
| **activity** | See what was saved, recalled and corrected lately            |

The activity tab also leads to two bigger jobs. **write a document** builds a report or a handbook
from what your team knows, and **import a mailbox or archive** brings in history you already have.

A **capture** is the original text of something saved with `sibyl remember`, by an agent, or by an
import. Open one to read it and see where it came from. Some captures are linked to nothing else in
the graph yet. They are saved, and search finds them.

Owners and admins also see activity from the [audit log](../admin/audit-log.md), such as recent
recalls and which agents have read memory.

### Correct a Memory

To change a memory's words, open it and choose **fix this memory**. Agents get the new words too,
and the old ones stay in the memory's history. If you had shared the memory, the shared copy is
hidden until you share it again, and Sibyl tells you so. Some memories you can edit but not correct,
such as a colleague's in a project you don't maintain. Then agents can still recall the note that
the memory was saved from, with the old words, and Sibyl tells you who can correct it.

If what you open is itself a shared copy, only the copy changes. The memory that it was made from
keeps the old words for everyone who can read it, so correct that one too.

To take it out of use, choose **fix this memory**, then **delete or hide it**, and pick what is the
matter. Sibyl first shows what the change will affect. Every choice except **bring it back** stops
the memory from being recalled. **correct or hide it** on a capture does the same.

| Choose                   | When                                         |
| ------------------------ | -------------------------------------------- |
| it's wrong               | It is not true                               |
| it's out of date         | It was true, and no longer is                |
| it repeats another note  | The same thing is already saved              |
| another note replaces it | Something newer should be found instead      |
| it's sensitive           | It should not be shown                       |
| hide it from agents      | It is true, but gets in the way              |
| black out the words      | Its text should be hidden                    |
| delete it                | It should be gone from recall, text included |
| bring it back            | You want to take back an earlier correction  |

A memory you saved in the web app has only one choice: **delete this memory**. That cannot be
undone.

**bring it back** appears on a note that was corrected before. Owners and admins find the note under
**activity**. Anyone who may correct it can run `sibyl correct <id> --action restore`.

`sibyl correct` makes the same corrections on the [command line](../cli/memory.md).

::: warning Blacking out and deleting hide the text, and the server keeps it

That is how a memory can be brought back. Whoever saved the memory may also have a private copy
under **captures**. To hide those words too, they open the capture and choose **correct or hide it**
once more.

If a memory holds a password or a key, black it out or delete it. Fixing its words isn't enough,
because the old ones stay in its history. Change the password or key either way.

:::

Deleting a project takes its tasks, epics and memories out of the graph. The notes those memories
were saved from stay, and agents can still recall them. Delete the ones you do not want kept before
you delete the project.

## Search

Search looks for meaning as well as exact words. You can limit it to memory, raw notes, docs or
code, and **filter** narrows it further, for example by kind and date.

![Search results for a sentence, each with its kind, its project and who saved it](/screenshots/web-search.png)

## Settings

Everyone can change their profile, theme and password, see their organizations and teams, and see
and revoke their own API keys.

The rest is for owners and admins:

- **[API keys](../api/auth-api-keys.md)**, under **security**, to create one
- **data** to download the organization's graph as a file, or restore one
- **AI models** for model and embedding keys, and which model does what. They belong to the whole
  server, so only a server administrator sees this one
- **[audit log](../admin/audit-log.md)** for sign-ins and access
- **[backups](../admin/backup-restore.md)** for scheduled backups
- **system** for the health of the server
