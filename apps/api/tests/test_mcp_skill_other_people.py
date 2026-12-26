"""What the server's skill says about other people, seen from their accounts.

A person can show a memory to everybody, or take it away from everybody, and
that person's own client never tells. So other members of the organization look
here, over MCP, at a daemon that runs as it does for people. When a test fails,
the skill tells agents something that the server no longer does.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args
from uuid import uuid4

import httpx2 as httpx
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from sibyl.mcp_tools.contracts import AFTER_CONTEXT, SaveScope
from sibyl.server import INSTRUCTIONS, SKILL_DIR
from tests.harness.embedded_daemon import embedded_daemon, expect
from tests.test_mcp_tool_descriptions import ADDED_BY_CLIENTS, NOT_ABOUT_READERS

pytest.importorskip("surrealdb")

SKILL = " ".join((SKILL_DIR / "SKILL.md").read_text().split())
_PASSWORD = "correct-horse-battery-staple-42"


class RefusedError(Exception):
    """The tool answered with an error."""


@dataclass
class Person:
    """One account's MCP client."""

    client: Client
    project: str = ""

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        answer = await self.client.call_tool(tool, arguments)
        text = "\n".join(getattr(part, "text", "") for part in answer.content)
        if answer.is_error:
            raise RefusedError(text)
        return json.loads(text)

    async def remember(self, title: str, content: str, **more: Any) -> dict[str, Any]:
        return await self.call(
            "remember", title=title, content=content, kind="decision", project=self.project, **more
        )

    async def correct(self, memory: dict[str, Any], action: str, **data: Any) -> None:
        answer = await self.call(
            "manage",
            action="correct_memory",
            entity_id=memory["raw_memory_id"],
            data={"action": action, "reason": "It changed.", **data},
        )
        if not answer["success"]:
            raise RefusedError(answer["message"])

    async def context(self, about: str) -> str:
        """Every text that `context` hands over."""
        pack = await self.call("context", goal=about, project=self.project)
        return "\n".join(item["content"] for part in pack["sections"] for item in part["items"])

    async def search(self, words: str) -> str:
        found = await self.call(
            "search", query=words, project=self.project, limit=50, content_max_chars=2000
        )
        texts = "\n".join(result["content"] for result in found["results"])
        return texts.replace("<mark>", "").replace("</mark>", "")

    async def finds(self, about: str, text: str) -> None:
        """Wait until the background jobs have made the text readable."""
        deadline = time.monotonic() + 30
        while text not in await self.context(about):
            assert time.monotonic() < deadline, f"{text!r} never came up for {about!r}"
            await asyncio.sleep(0.25)


@dataclass
class Shop:
    """A server where Ada owns the organization.

    Ben and Dana are ordinary members. Cem is one too, and may write in the
    project.
    """

    api: httpx.Client
    log: Path
    project: str
    tokens: dict[str, str]
    ids: dict[str, str]

    @asynccontextmanager
    async def people(self) -> AsyncIterator[tuple[Person, Person]]:
        async with self.person("ada") as ada, self.person("ben") as ben:
            yield ada, ben

    @asynccontextmanager
    async def person(self, name: str) -> AsyncIterator[Person]:
        url = str(self.api.base_url).replace("/api/", "/mcp")
        headers = {"Authorization": f"Bearer {self.tokens[name]}"}
        async with (
            httpx.AsyncClient(headers=headers, timeout=60) as http_client,
            Client(streamable_http_client(url, http_client=http_client)) as client,
        ):
            yield Person(client, self.project)

    def as_ada(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, key: str = ""
    ) -> Any:
        headers = {"Authorization": f"Bearer {self.tokens['ada']}"}
        if key:
            headers["Idempotency-Key"] = key
        response = self.api.request(method, path, json=body, headers=headers)
        return expect(response, 200, self.log).json()

    def new_memories_are(self, scope: str) -> None:
        self.as_ada("PATCH", f"/projects/{self.project}/settings", {"default_memory_scope": scope})


def _account(name: str, **more: str) -> dict[str, str]:
    return {"email": f"{name}@example.com", "password": _PASSWORD, "name": name, **more}


@pytest.fixture(scope="module")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Shop]:
    home = tmp_path_factory.mktemp("home")
    log = home / "sibyld.log"
    with embedded_daemon(home, log) as url, httpx.Client(base_url=url, timeout=60) as api:

        def signup(name: str, **more: str) -> dict[str, Any]:
            # Without cookies, which would sign the next person in as this one.
            response = httpx.post(f"{url}/auth/local/signup", json=_account(name, **more))
            return expect(response, 201, log).json()

        ada = signup("ada")
        shop = Shop(api, log, "", {"ada": ada["access_token"]}, {"ada": ada["user"]["id"]})
        for name in ("ben", "cem", "dana"):
            invitation = shop.as_ada(
                "POST",
                f"/orgs/{ada['organization']['slug']}/invitations",
                {"email": f"{name}@example.com", "role": "member"},
            )["invitation"]
            member = signup(name, invite_token=invitation["accept_url"].split("/")[-2])
            assert member["organization"]["id"] == ada["organization"]["id"]
            shop.tokens[name] = member["access_token"]
            shop.ids[name] = member["user"]["id"]

        async def add_project() -> str:
            async with shop.people() as (ada_, _ben):
                added = await ada_.call(
                    "add", entity_type="project", title="Bookshop", content="Sells used books"
                )
                return added["id"]

        shop.project = asyncio.run(add_project())
        shop.as_ada("POST", f"/projects/{shop.project}/members", {"user_id": shop.ids["cem"]})
        yield shop


@pytest.fixture(autouse=True)
def _new_memories_are_private_again(shop: Shop) -> Iterator[None]:
    """Put back what a test sets, because the tests of this file share one server."""
    yield
    shop.new_memories_are("private")


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["private", "project"])
@pytest.mark.parametrize("named", ["private", "project", None])
async def test_the_call_decides_who_reads_the_memory(
    shop: Shop, setting: str, named: str | None
) -> None:
    text = f"Named {named} where new memories are {setting}."
    readers = {} if named is None else {"memory_scope": named}
    async with shop.people() as (ada, ben):
        shop.new_memories_are(setting)
        saved = await ada.remember(f"Appointment {named} {setting}", text, **readers)
        assert saved["memory_scope"] == (named or setting)
        assert (saved["scope_resolution"] is None) == (named is not None)

        await ada.finds(f"Appointment {named} {setting}", text)

        found = await ben.context(f"Appointment {named} {setting}")
        found += await ben.search(f"Appointment {named} {setting}")
    assert (text in found) == (saved["memory_scope"] == "project")
    assert "Always pass `memory_scope`. Without it the project's setting decides" in SKILL
    assert "- `private`: for this person alone, and whenever they did not say." in SKILL
    assert "Only this account finds it" in SKILL
    assert "- `project`: for the team. Every member of the organization can read it" in SKILL
    # Ben is no member of the project, so "the project's members" would be too few.
    assert "`private` (only this account finds it) or `project` (the whole organ" in INSTRUCTIONS
    readers_of = get_args(SaveScope)[1].description
    assert "`private` for this account only, `project` for every member of the organ" in readers_of


@pytest.mark.asyncio
@pytest.mark.parametrize(("wrong", "right"), [("project", "private"), ("private", "project")])
async def test_a_memory_with_the_wrong_readers_is_deleted_and_saved_again(
    shop: Shop, wrong: str, right: str
) -> None:
    title = f"Dentist, {right}"
    async with shop.people() as (ada, ben):
        first = await ada.remember(title, "Friday at nine.", memory_scope=wrong)
        await (ada if wrong == "private" else ben).finds(title, "Friday at nine.")

        await ada.correct(first, "delete")
        saved = await ada.remember(title, "Friday at nine, again.", memory_scope=right)

        assert saved["memory_scope"] == right
        await ada.finds(title, "Friday at nine, again.")
        found = await ben.context(title) + await ben.search(title)
    assert ("Friday at nine" in found) == (right == "project")
    assert "If it is wrong, `delete` the memory and save it again" in SKILL


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "kind"), [("remember", "kind"), ("add", "entity_type")])
async def test_a_private_memory_is_shared_by_saving_it_again_for_others(
    shop: Shop, tool: str, kind: str
) -> None:
    async with shop.people() as (ada, ben):

        async def save(content: str, **more: Any) -> dict[str, Any]:
            named = {"title": f"Party, {tool}", kind: "decision", "project": ada.project}
            return await ada.call(tool, content=content, **named, **more)

        private = await save("A cake for Ben.", memory_scope="private", tags=["surprise"])
        shared = await save("The cake comes at six.", memory_scope="project")
        assert (shared["id"], shared["memory_scope"]) == (private["id"], "project")
        assert shared["left_out"] == {"tags": ["surprise"]}

        shop.new_memories_are("project")
        later = await save("The cake comes at seven.")
        assert (later["memory_scope"], later["left_out"]) == ("project", None)
        await ben.finds(f"Party, {tool}", "The cake comes at seven.")
        found = ""
        for words in (f"Party, {tool}", "A cake for Ben", "The cake comes at six"):
            found += await ben.context(words) + await ben.search(words)
            # Not even for whoever saved both, and found by its own words.
            found += await ada.context(words) + await ada.search(words)
    assert "A cake for Ben." not in found
    assert "The cake comes at six." not in found
    assert "that this person used before, your text takes the place of theirs." in SKILL


@pytest.mark.asyncio
async def test_context_and_search_have_the_id_for_a_correction(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        saved = await ada.remember("Key to the cellar", "Ada has it.", memory_scope="project")
        await ada.finds("Key to the cellar", "Ada has it.")

        pack = await ada.call(
            "context", goal="Key to the cellar", project=ada.project, markdown_token_budget=None
        )
        found = await ada.call("search", query="Key to the cellar", project=ada.project)

        assert pack["usage_hint"] == AFTER_CONTEXT
        assert f"_Hint: {AFTER_CONTEXT}_" in pack["markdown"]
        entries = [item for part in pack["sections"] for item in part["items"]]
        (entry,) = [item for item in entries if item["id"] == saved["id"]]
        (result,) = [result for result in found["results"] if result["id"] == saved["id"]]
        assert entry["metadata"]["raw_memory_id"] == saved["raw_memory_id"]
        assert result["metadata"]["raw_memory_id"] == saved["raw_memory_id"]

        await ada.correct(
            {"raw_memory_id": f"raw_memory:{saved['raw_memory_id']}"},
            "revise",
            revised_content="Ben has it.",
        )
        await ada.finds("Key to the cellar", "Ben has it.")
    assert "An ID that starts with `raw_memory:` works in its place." in SKILL


@pytest.mark.asyncio
async def test_a_memory_goes_by_the_id_of_its_text_wherever_a_tool_takes_an_id(shop: Shop) -> None:
    long = "\n\n".join(f"Shelf {n}. " + "Jars, jars and more jars. " * 60 for n in range(1, 13))
    async with shop.people() as (ada, _ben):
        saved = await ada.remember("Where the jars are", long, memory_scope="private")
        await ada.finds("Where the jars are", "Shelf 1.")
        named = f"raw_memory:{saved['raw_memory_id']}"

        for text_id in (named, saved["raw_memory_id"]):
            whole = await ada.call(
                "fetch_slice", entity_id=text_id, window=64, content_max_chars=50_000
            )
            assert whole["parent_id"] == saved["id"]
            assert len(whole["passages"]) > 1
            assert "Shelf 12." in whole["passages"][-1]["content"]

        about = {"project": ada.project, "memory_scope": "private"}
        lids = await ada.call(
            "remember",
            title="Lids for the jars",
            content="They are in the drawer.",
            related_to=[f"supports:{named}"],
            **about,
        )
        await ada.finds("Lids for the jars", "They are in the drawer.")
        for named in (f"raw_memory:{lids['raw_memory_id']}", lids["raw_memory_id"]):
            near = await ada.call("expand_neighbors", entity_ids=[named])
            listed = await ada.call("explore", mode="related", entity_id=named)
            for linked in (near["neighbors"], listed["entities"]):
                assert ("SUPPORTS", saved["id"]) in {
                    (entry["relationship"], entry["id"]) for entry in linked
                }


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "form"), [("full", "raw_memory:{}"), ("bare", "{}")])
async def test_a_task_links_to_a_memory_by_the_id_of_its_text(
    shop: Shop, name: str, form: str
) -> None:
    async with shop.people() as (ada, _ben):
        title = f"The till sticks {name}"
        saved = await ada.remember(title, "Oil it.", memory_scope="private")
        await ada.finds(title, "Oil it.")
        task = await ada.call(
            "add",
            entity_type="task",
            title=f"Buy oil {name}",
            content="For the till.",
            project=ada.project,
            related_to=[form.format(saved["raw_memory_id"])],
        )
        deadline = time.monotonic() + 30
        while True:
            near = await ada.call("explore", mode="related", entity_id=task["id"])
            if saved["id"] in {entry["id"] for entry in near["entities"]}:
                break
            assert time.monotonic() < deadline, near
            await asyncio.sleep(0.25)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "form"), [("full", "raw_memory:{}"), ("bare", "{}")])
async def test_the_id_of_a_hidden_text_answers_like_one_that_names_nothing(
    shop: Shop, name: str, form: str
) -> None:
    async with shop.people() as (ada, ben):
        title = f"Birthday of Ben {name}"
        saved = await ada.remember(title, "A scarf would do.", memory_scope="private")
        await ada.finds(title, "A scarf would do.")
        hidden, nothing = saved["raw_memory_id"], str(uuid4())

        async def told(text_id: str, tool: str, **arguments: Any) -> str:
            try:
                answer = json.dumps(await ben.call(tool, **arguments))
            except RefusedError as refused:
                answer = str(refused)
            assert saved["id"] not in answer
            return answer.replace(text_id, "<id>")

        for tool, arguments in (
            ("fetch_slice", {"entity_id": form}),
            ("explore", {"mode": "related", "entity_id": form}),
            ("expand_neighbors", {"entity_ids": [form]}),
            (
                "manage",
                {
                    "action": "correct_memory",
                    "entity_id": form,
                    "data": {"action": "delete", "reason": "It changed."},
                },
            ),
            (
                "add",
                {
                    "entity_type": "task",
                    "title": "Wrap it",
                    "content": "In paper.",
                    "project": ben.project,
                    "related_to": [form],
                },
            ),
        ):
            asked = [
                await told(
                    text_id, tool, **json.loads(json.dumps(arguments).replace("{}", text_id))
                )
                for text_id in (hidden, nothing)
            ]
            assert asked[0] == asked[1], tool
        assert "A scarf would do." in await ada.context(title)


@pytest.mark.asyncio
async def test_an_error_has_a_kind_and_a_review_an_intent_of_their_own(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        saved = await ada.call(
            "remember",
            title="Till shows E42",
            content="The drawer was open. Close it and restart the till.",
            kind="error_pattern",
            project=ada.project,
            memory_scope="private",
        )
        await ada.finds("Till shows E42", "The drawer was open.")
        found = await ada.call("search", query="E42", types=["error_pattern"], project=ada.project)
        review = await ada.call(
            "context", goal="Till shows E42", intent="review", project=ada.project
        )
    assert [result["id"] for result in found["results"]] == [saved["id"]]
    assert review["intent"] == "review"
    assert saved["id"] in json.dumps(review["sections"])


@pytest.mark.asyncio
async def test_a_memory_saved_with_add_has_the_projects_readers_and_no_way_back(
    shop: Shop,
) -> None:
    shop.new_memories_are("project")
    async with shop.people() as (ada, ben):
        entry = await ada.call(
            "add",
            entity_type="decision",
            title="Flour from the mill",
            content="We buy flour from the mill.",
            project=ada.project,
        )
        assert "raw_memory_id" not in entry
        await ben.finds("Flour from the mill", "We buy flour from the mill.")

        with pytest.raises(RefusedError, match="not found"):
            await ada.correct({"raw_memory_id": entry["id"]}, "delete")
    assert "Use `add` only for projects and tasks. A memory saved with it cannot be corr" in SKILL


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["private", "project"])
@pytest.mark.parametrize("tool", ["add", "reflect"])
async def test_add_and_reflect_let_the_call_decide_who_reads_as_well(
    shop: Shop, tool: str, setting: str
) -> None:
    shop.new_memories_are(setting)

    def saves(words: str) -> dict[str, Any]:
        text = f"Decision: {words}, says {tool} for {setting}."
        named = {"title": text, "entity_type": "decision"} if tool == "add" else {"persist": True}
        return {"content": text, "project": shop.project, **named}

    async with shop.people() as (ada, ben):
        mine, ours = saves("we close early on my birthday"), saves("we close early on Fridays")
        await ada.call(tool, **mine, memory_scope="private")
        await ada.call(tool, **ours, memory_scope="project")
        await ada.finds(mine["content"], mine["content"])
        await ben.finds(ours["content"], ours["content"])
        for name in ("context", "search"):
            assert "my birthday" not in await getattr(ben, name)(mine["content"])

        # Ben may read in the project, and not write.
        with pytest.raises(RefusedError, match="unverified_membership"):
            await ben.call(tool, **saves("we close early on Sundays"), memory_scope="project")
        with pytest.raises(RefusedError, match="'private' or 'project'"):
            await ada.call(tool, **saves("we never close"), memory_scope="team")
        assert not {"Sundays", "never"} & set((await ada.context(mine["content"])).split())
        if tool == "reflect":
            # Without `persist` it needs no project, and saves nothing for anybody.
            shown = await ada.call(tool, content="Decision: we sell maps.", memory_scope="project")
            assert (shown["total_candidates"], shown["persisted_count"]) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["task", "epic", "project"])
async def test_a_task_has_no_readers_of_its_own_and_add_says_so(shop: Shop, kind: str) -> None:
    async with shop.people() as (ada, _ben):
        with pytest.raises(RefusedError, match=r"Nothing was saved\. `memory_scope` is for memor"):
            await ada.call(
                "add",
                entity_type=kind,
                title=f"Paint the attic, {kind}",
                content="In green.",
                project=ada.project,
                memory_scope="private",
            )
        found = await ada.call("explore", mode="list", types=[kind])
    assert "Paint the attic" not in json.dumps(found)


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["private", "project"])
async def test_a_private_memory_is_refused_under_the_title_of_ones_own_shared_one(
    shop: Shop, setting: str
) -> None:
    async with shop.people() as (ada, ben):
        shared = await ada.remember(f"Closing time, {setting}", "Six.", memory_scope="project")
        await ada.finds(f"Closing time, {setting}", "Six.")
        shop.new_memories_are(setting)

        refusal = "title belongs to an entry shared with the project.*save with the scope `project`"
        with pytest.raises(RefusedError, match=refusal):
            await ada.remember(f"Closing time, {setting}", "Seven.", memory_scope="private")

        assert "Seven." not in await ada.context(f"Closing time, {setting}")

        bens = await ben.remember(f"Closing time, {setting}", "Eight.", memory_scope="private")
        assert bens["memory_scope"] == "private"
        assert bens["id"] != shared["id"]
        await ben.finds(f"Closing time, {setting}", "Eight.")
        assert "Eight." not in await ada.context(f"Closing time, {setting}")
        await ada.finds(f"Closing time, {setting}", "Six.")
    assert "**This title belongs to an entry shared with others:** use another title." in SKILL


@pytest.mark.asyncio
async def test_a_retry_that_names_other_readers_is_a_different_request(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        request = {"title": "Cash box", "content": "Count it at six.", "idempotency_key": "cash"}
        saved = await ada.remember(**request, memory_scope="private")
        again = await ada.remember(**request, memory_scope="private")
        assert again["raw_memory_id"] == saved["raw_memory_id"]

        with pytest.raises(RefusedError, match="already used for a different request"):
            await ada.remember(**request, memory_scope="project")


@pytest.mark.asyncio
async def test_manage_takes_the_key_and_the_revision_beside_data_or_in_it(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        task = {"entity_type": "task", "title": "Wax the counter", "content": "It is dull."}
        task_id = (await ada.call("add", **task, project=ada.project))["id"]
        note = {"content": "Use the beeswax.", "author_type": "agent"}

        async def noted(data: dict[str, Any] = note, **beside: Any) -> dict[str, Any]:
            return await ada.call(
                "manage", action="add_note", entity_id=task_id, data=data, **beside
            )

        # A retry can send it in the other place.
        saved = await noted(idempotency_key="wax")
        for again in (
            await noted(idempotency_key="wax"),
            await noted({**note, "idempotency_key": "wax"}),
            await noted({**note, "idempotency_key": "wax"}, idempotency_key="wax"),
        ):
            assert again["data"]["mutation_receipt"]["replayed"] is True
            assert again["data"]["note_id"] == saved["data"]["note_id"]
        with pytest.raises(RefusedError, match="`idempotency_key` and the one in `data` differ"):
            await noted({**note, "idempotency_key": "wax"}, idempotency_key="polish")
        assert len(shop.as_ada("GET", f"/tasks/{task_id}/notes")["notes"]) == 1

        async def revised(title: str, *, data: dict[str, Any], **beside: Any) -> dict[str, Any]:
            return await ada.call(
                "manage",
                action="update_task",
                entity_id=task_id,
                data={"title": title, **data},
                **beside,
            )

        read = shop.as_ada("GET", f"/entities/{task_id}")["revision"]
        await revised("Wax the long counter", data={}, expected_revision=read)
        for outdated in (
            {"data": {}, "expected_revision": read},
            {"data": {"expected_revision": read}},
        ):
            refused = await revised("Wax the shelf", **outdated)
            assert refused["success"] is False
            assert "revision" in refused["message"].lower(), refused
        with pytest.raises(RefusedError, match="`expected_revision` and the one in `data` differ"):
            await revised("Wax the shelf", data={"expected_revision": read}, expected_revision=99)
        assert shop.as_ada("GET", f"/entities/{task_id}")["name"] == "Wax the long counter"


@pytest.mark.asyncio
async def test_a_teams_memory_is_for_its_members_and_those_who_run_the_organization(
    shop: Shop,
) -> None:
    text = "The oven is ours until noon."
    team = shop.as_ada("POST", "/teams", {"name": "Bakers"})
    for name in ("ben", "cem"):
        shop.as_ada("POST", f"/teams/{team['id']}/members", {"user_id": shop.ids[name]})
    response = shop.api.post(
        "/memory/raw",
        json={
            "title": "Oven times",
            "raw_content": text,
            "memory_scope": "team",
            "scope_key": team["memory_scope_key"],
        },
        headers={"Authorization": f"Bearer {shop.tokens['cem']}"},
    )
    expect(response, 200, shop.log)

    async def reads(name: str) -> bool:
        async with shop.person(name) as person:
            pack = await person.call("context", goal="Oven times", all_projects=True)
        return text in json.dumps(pack)

    assert {name for name in ("ada", "ben", "dana") if await reads(name)} == {"ada", "ben"}
    assert "`team` are for its members, and for the owners and admins of the" in SKILL


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["superseded", "duplicate", "related_to"])
async def test_a_private_replacement_leaves_a_shared_memory_to_everybody_else(
    shop: Shop, how: str
) -> None:
    async with shop.people() as (ada, ben):
        shop.new_memories_are("project")
        old = await ada.remember(f"Returns within 14 days, {how}", f"Fourteen days, {how}.")
        shop.new_memories_are("private")
        assert old["memory_scope"] == "project"
        await ben.finds(f"Returns {how}", f"Fourteen days, {how}.")

        declared = [f"supersedes:{old['id']}"] if how == "related_to" else []
        new = await ada.remember(
            f"Returns within 30 days, {how}", f"Thirty days, {how}.", related_to=declared
        )
        assert new["memory_scope"] == "private"
        await ada.finds(f"Returns {how}", f"Thirty days, {how}.")
        if how != "related_to":
            other = {"superseded": "replacement_source_id", "duplicate": "duplicate_of_source_id"}
            with pytest.raises(RefusedError, match="has_fewer_readers"):
                await ada.correct(old, how, **{other[how]: new["raw_memory_id"]})

        found = [await ben.search(f"Returns {how}"), await ben.context(f"Returns {how}")]
        hers = [await ada.search(f"Returns {how}"), await ada.context(f"Fourteen days, {how}")]

    assert all(f"Fourteen days, {how}." in text for text in found)
    assert all(f"Thirty days, {how}." not in text for text in found)
    assert {f"Fourteen days, {how}." in text for text in hers} == {how != "related_to"}
    assert "are refused if the other memory has fewer readers" in SKILL
    assert "hides the old one only from readers of the new one" in SKILL


@pytest.mark.asyncio
async def test_a_revised_memory_keeps_its_readers(shop: Shop) -> None:
    async with shop.people() as (ada, ben):
        shop.new_memories_are("project")
        memory = await ada.remember("Vans leave at nine", "The vans leave at nine.")
        shop.new_memories_are("private")
        await ben.finds("When vans leave", "The vans leave at nine.")

        await ada.correct(memory, "revise", revised_content="The vans leave at seven.")

        await ben.finds("When vans leave", "The vans leave at seven.")
        found = await ben.search("vans leave")
        assert "The vans leave at seven." in found
        assert "The vans leave at nine." not in found + await ben.context("When vans leave")
    assert "`revise` keeps the title and the readers" in SKILL


@pytest.mark.asyncio
async def test_what_a_task_holds_cannot_be_deleted_and_stays_readable(shop: Shop) -> None:
    async with shop.people() as (ada, ben):

        async def task(action: str, **data: Any) -> dict[str, Any]:
            return await ada.call("manage", action=action, entity_id=task_id, data=data)

        added = await ada.call(
            "add",
            entity_type="task",
            title="Mend the till",
            content="The drawer is jammed.",
            project=ada.project,
        )
        task_id = added["id"]
        await task("add_note", content="The spring is bent.", author_type="agent")
        await task("complete_task", learnings="Oil the spring each month.")
        lesson = f"episode_{task_id}"

        async def read(entity_id: str) -> str:
            opened = await ben.call("fetch_slice", entity_id=entity_id, window=64)
            return "\n".join(passage["content"] for passage in opened["passages"])

        async def says(entity_id: str, text: str) -> str:
            """Wait until a background job has written the entry."""
            deadline, said = time.monotonic() + 30, ""
            while text not in said:
                assert time.monotonic() < deadline, said
                await asyncio.sleep(0.25)
                with suppress(RefusedError):
                    said = await read(entity_id)
            return said

        await says(lesson, "Oil the spring each month.")

        for entity_id in (task_id, lesson):
            with pytest.raises(RefusedError, match="Entity not found"):
                await ada.correct({"raw_memory_id": entity_id}, "delete")

        await task("update_task", title="Mend it", description="Removed.")
        assert "Oil the spring each month." in await read(lesson)
        await task("complete_task", learnings="Nothing more.")
        taught = await says(lesson, "Nothing more.")
        assert "Oil the spring" not in taught
        assert "drawer is jammed" not in taught
        assert "Oil the spring" not in await ben.search("Mend the till oil the spring each month")

        await task("archive_task")
        assert await read(task_id) == "Removed."
        assert "The spring is bent." in await ben.search("spring bent")
        archived = await ben.call("explore", mode="list", types=["task"], status="archived")
        assert "Mend the till" in json.dumps(archived)
        assert "The drawer is jammed." not in json.dumps(archived)
    assert "overwrite the `description` with `update_task`" in SKILL
    assert "and what it taught by running `complete_task` again. An old task title and" in SKILL
    assert "They take the place of the old ones after a few seconds." in SKILL


@pytest.mark.asyncio
async def test_those_who_may_not_write_or_correct_are_told_so(shop: Shop) -> None:
    async with shop.people() as (ada, ben), shop.person("cem") as cem:
        memory = await ada.remember(
            "Tea is two euros", "A cup of tea costs two euros.", memory_scope="project"
        )
        with pytest.raises(RefusedError, match="unverified_membership"):
            await ben.call(
                "add", entity_type="task", title="Buy tea", content="None left", project=ben.project
            )
        with pytest.raises(RefusedError, match="unverified_membership"):
            await ben.remember("Tea is sold out", "No tea left.", memory_scope="project")
        with pytest.raises(RefusedError, match="project_write_not_allowed"):
            await ben.correct(memory, "stale")
        with pytest.raises(RefusedError, match="project_maintainer_required"):
            await cem.correct(memory, "stale")
        await cem.call(
            "add",
            entity_type="task",
            title="Correct the price of tea",
            content="Tea costs three euros now.",
            project=cem.project,
        )
        await ada.finds("Correct the price of tea", "Tea costs three euros now.")

        own = await cem.remember("Milk is one euro", "Milk costs one euro.", memory_scope="project")
        await cem.correct(own, "stale")
        kept = await ben.remember("Ben likes tea", "Ben likes tea.", memory_scope="private")
        assert kept["memory_scope"] == "private"
    assert "**`unverified_membership` or `project_write_not_allowed`:** you can read" in SKILL
    assert "**`project_maintainer_required`:** somebody else saved this." in SKILL
    assert "offer a task that says what is right. Do not save a second version." in SKILL


@pytest.mark.asyncio
async def test_a_deleted_credential_is_gone_for_others_and_the_server_keeps_it(shop: Shop) -> None:
    async with shop.people() as (ada, ben):
        memory = await ada.remember("Alarm", "The code is 0451.", memory_scope="project")
        await ben.finds("Alarm", "The code is 0451.")

        await ada.correct(memory, "delete")
        assert "0451" not in await ben.context("Alarm") + await ben.search("Alarm")

        await ada.correct(memory, "restore")
        await ben.finds("Alarm", "The code is 0451.")
    assert "If a credential was stored, `delete` the memory at once." in SKILL
    assert "because the server keeps deleted text" in SKILL


@pytest.mark.asyncio
async def test_restore_brings_back_what_was_hidden_and_never_an_older_text(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        memory = await ada.remember("Price of plums", "Plums cost two euros.")
        await ada.correct(memory, "revise", revised_content="Plums cost four euros.")
        with pytest.raises(RefusedError, match="hides this memory, so there is nothing to restore"):
            await ada.correct(memory, "restore")
        await ada.finds("Price of plums", "Plums cost four euros.")
        assert "Plums cost two" not in await ada.context("Price of plums")

        await ada.correct(memory, "stale")
        assert "Plums" not in await ada.context("Price of plums")
        await ada.correct(memory, "restore")
        await ada.finds("Price of plums", "Plums cost four euros.")

        await ada.correct(memory, "revise", revised_content="Plums cost two euros.")
        await ada.finds("Price of plums", "Plums cost two euros.")
    assert "`restore`: a correction hid it by mistake." in SKILL
    # `test_a_restore_leaves_the_copies_hidden` holds it.
    assert "Shared copies stay hidden until the person shares it again." in SKILL
    assert "To undo a `revise`, `revise` again with the old text." in SKILL


@pytest.mark.asyncio
async def test_a_restore_that_found_nothing_hidden_does_nothing_later_either(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        memory = await ada.remember("Price of quinces", "Quinces cost six euros.")
        saved_id = memory["raw_memory_id"]
        body = {"action": "restore", "reason": "Is it hidden?"}

        async def restored(way: str) -> dict[str, Any]:
            if way == "mcp":
                return await ada.call(
                    "manage",
                    action="correct_memory",
                    entity_id=saved_id,
                    data={**body, "idempotency_key": "quinces"},
                )
            path = f"/memory/inspect/{saved_id}/corrections"
            answer = shop.as_ada("POST", path, body, key="quinces")
            return {"success": answer["applied"], "data": answer}

        def stored() -> list[Any]:
            memory = shop.as_ada("GET", f"/memory/inspect/{saved_id}")
            # The audit log notes the refusals too, and they are listed with the corrections.
            history = [one for one in memory["correction_history"] if "audit_event_id" not in one]
            return [memory["revision"], memory["lifecycle"]["state"], history]

        before = stored()
        for way in ("mcp", "rest"):
            first = await restored(way)
            assert first["success"] is False
            assert first["data"]["reason"] == "nothing_to_restore"
            assert stored() == before
        # Somebody hides it, and only then do the retries arrive.
        await ada.correct(memory, "stale")
        hidden = stored()
        for way in ("mcp", "rest"):
            assert (await restored(way))["success"] is False
            assert stored() == hidden
        assert "Quinces" not in await ada.context("Price of quinces")

        await ada.correct(memory, "restore")
        await ada.finds("Price of quinces", "Quinces cost six euros.")


@pytest.mark.asyncio
async def test_a_restored_memory_keeps_the_text_that_it_has(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        memory = await ada.remember("Price of medlars", "Medlars cost six euros.")
        await ada.correct(memory, "stale")
        await ada.correct(memory, "revise", revised_content="Medlars cost nine euros.")
        answer = await ada.call(
            "manage",
            action="correct_memory",
            entity_id=memory["raw_memory_id"],
            data={"action": "restore", "reason": "It is right after all."},
        )
        assert answer["message"].endswith("Its text is the same as before.")
        await ada.finds("Price of medlars", "Medlars cost nine euros.")


@pytest.mark.asyncio
async def test_a_restore_does_not_blame_a_correction_for_a_newer_entry(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        old = await ada.remember("Price of sloes", "Sloes cost six euros.")
        await ada.finds("Price of sloes", "Sloes cost six euros.")
        await ada.remember(
            "New price of sloes", "Sloes cost nine euros.", related_to=[f"supersedes:{old['id']}"]
        )
        with pytest.raises(RefusedError, match=r"leaves it out, a newer entry may have replaced"):
            await ada.correct(old, "restore")


@pytest.mark.asyncio
async def test_a_client_that_adds_to_every_call_can_save_and_correct(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        # `manage` has an `action` of its own.
        added = {name: value for name, value in ADDED_BY_CLIENTS.items() if name != "action"}
        note = {"content": "Rowan berries cost six euros.", "project": shop.project}
        saved = await ada.call("remember", title="Price of rowan berries", **note, **added)
        assert saved["ignored_arguments"] == list(added)
        await ada.finds("Price of rowan berries", "Rowan berries cost six euros.")
        for tool, arguments in {
            "add": {"title": "Rowan berries again", **note},
            "reflect": note,
            "synthesis_draft": {"goal": "rowan", "remember": True, "project": shop.project},
            "manage": {
                "action": "correct_memory",
                "entity_id": saved["raw_memory_id"],
                "data": {"action": "stale", "reason": "Out of season."},
            },
        }.items():
            answer = await ada.call(tool, **arguments, **added)
            assert answer.get("success", True), answer
            assert answer["ignored_arguments"] == list(added), tool


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["add", "remember", "reflect"])
async def test_a_save_stores_nothing_if_its_answer_would_tell_too_late(
    shop: Shop, tool: str
) -> None:
    # The setting would show the text to everybody.
    shop.new_memories_are("project")
    text = f"Decision: we keep the spare key for {tool} in the red tin."
    named = {"title": f"Spare key for {tool}"} if tool != "reflect" else {"persist": True}
    call = {"content": text, "project": shop.project, **named}

    def stored() -> list[Any]:
        return [
            row
            for query in (
                "SELECT uuid FROM entity WHERE content CONTAINS $text;",
                "SELECT uuid FROM raw_captures WHERE raw_content CONTAINS $text;",
            )
            for row in shop.as_ada(
                "POST", "/admin/debug/query", {"cypher": query, "params": {"text": text}}
            )["rows"]
        ]

    async with shop.people() as (ada, ben):
        with pytest.raises(RefusedError, match=r"Nothing was done.*`memory_scope`"):
            await ada.call(tool, **call, visibility="private")
        if tool != "reflect":
            with pytest.raises(RefusedError, match=r"`memory_scope` in `metadata`.*take `memory_s"):
                await ada.call(tool, **call, metadata={"memory_scope": "private"})
        with pytest.raises(RefusedError, match=r"Nothing was done.*no trial run"):
            await ada.call(tool, **call, memory_scope="private", dry_run=True)
        assert not stored()
        shop.new_memories_are("private")
        if tool != "reflect":
            call["metadata"] = NOT_ABOUT_READERS
        saved = await ada.call(tool, **call, memory_scope="private", dry_run=False)
        assert saved["ignored_arguments"] == ["dry_run"]
        await ada.finds(text, text)
        assert stored()
        if tool != "reflect":
            metadata = shop.as_ada("GET", f"/entities/{saved['id']}")["metadata"]
            assert {key: metadata.get(key) for key in NOT_ABOUT_READERS} == NOT_ABOUT_READERS
        assert text not in await ben.context(text)


@pytest.mark.asyncio
async def test_a_change_that_was_only_to_be_tried_is_not_made(shop: Shop) -> None:
    async with shop.people() as (ada, _ben):
        task = {"entity_type": "task", "title": "Sweep the cellar", "content": "It is dusty."}
        task_id = (await ada.call("add", **task, project=ada.project))["id"]
        done = {
            "action": "complete_task",
            "entity_id": task_id,
            "data": {"learnings": "Sweep the cellar before the coal comes."},
        }

        def stored() -> tuple[int, str]:
            entity = shop.as_ada("GET", f"/entities/{task_id}")
            return entity["revision"], entity["metadata"]["status"]

        before = stored()
        with pytest.raises(RefusedError, match=r"Nothing was done.*no trial run"):
            await ada.call("manage", **done, dryRun=True)
        assert stored() == before
        answer = await ada.call("manage", **done, dryRun=False)
        assert answer["ignored_arguments"] == ["dryRun"]
        assert stored() == (before[0] + 1, "done")


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["add", "remember", "reflect"])
async def test_a_tool_that_saves_can_hide_an_older_entry_and_says_so(shop: Shop, tool: str) -> None:
    async with shop.people() as (ada, _ben):
        title = f"Opening hours for {tool}"
        text = f"The shop opens at nine, says {tool}."
        scope = "private" if tool == "reflect" else "project"
        old = await ada.remember(title, text, memory_scope=scope)
        await ada.finds(title, text)
        newer = "Decision: the shop opens at ten"
        if tool == "reflect":
            # It takes no such link, but it reads the words of the notes.
            notes = f"{newer}, which replaces {old['raw_memory_id']}"
            answer = await ada.call(tool, content=notes, project=ada.project, persist=True)
            (saved,) = answer["candidates"]
            assert saved["metadata"]["invalidated_source_ids"] == [old["raw_memory_id"]]
        else:
            assert text in await ada.search(title)
            await ada.call(
                tool,
                title=f"Summer hours for {tool}",
                content=newer,
                project=ada.project,
                related_to=[f"supersedes:{old['id']}"],
                **({"entity_type": "decision"} if tool == "add" else {"kind": "decision"}),
            )
            # The raw copy stays in `context`.
            deadline = time.monotonic() + 20
            while text in await ada.search(title):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.25)
        (hints,) = [
            known.annotations
            for known in (await ada.client.list_tools()).tools
            if known.name == tool
        ]
    assert hints is not None
    assert hints.destructive_hint is True


@pytest.mark.asyncio
async def test_a_private_task_keeps_its_notes_and_lessons_and_answers_like_nothing(
    shop: Shop,
) -> None:
    response = shop.api.post(
        "/entities?sync=true",
        json={
            "name": "Buy a gift",
            "content": "It is a secret.",
            "entity_type": "task",
            "metadata": {"project_id": shop.project, "memory_scope": "private"},
        },
        headers={"Authorization": f"Bearer {shop.tokens['cem']}"},
    )
    expect(response, 201, shop.log)
    task_id = response.json()["id"]

    async with shop.people() as (ada, _ben), shop.person("cem") as cem:
        for action, data in (
            ("add_note", {"content": "A lamp would do."}),
            ("complete_task", {"learnings": "The market sells lamps."}),
        ):
            await cem.call("manage", action=action, entity_id=task_id, data=data)
        await cem.finds("Buy a gift, market sells lamps", "The market sells lamps.")
        await cem.finds("A lamp would do", "A lamp would do.")

        found = await ada.context("Buy a gift, market sells lamps")
        found += await ada.context("A lamp would do") + await ada.search("Buy a gift")
        assert not [text for text in ("secret", "lamp") if text in found]
        for unknown in (task_id, "task_000000000000"):
            with pytest.raises(RefusedError, match=f"Entity not found: {unknown}"):
                await ada.call("manage", action="start_task", entity_id=unknown)
            with pytest.raises(RefusedError, match=f"Entity not found: {unknown}"):
                await ada.call("fetch_slice", entity_id=unknown)
    assert "**`Entity not found`:** no entry has this ID, a correction hid it, or this" in SKILL
    assert "They become memories for all who can read the task." in SKILL


@pytest.mark.asyncio
async def test_an_owner_can_read_what_a_member_saved_privately(shop: Shop) -> None:
    async with shop.people() as (ada, ben):
        await ben.remember("Ben plans a gift", "Ben buys Ada a lamp.", memory_scope="private")
        await ben.finds("Gift", "Ben buys Ada a lamp.")
        assert "Ben buys Ada a lamp." not in await ada.context("Ben plans a gift")

    query = 'SELECT content FROM entity WHERE name = "Ben plans a gift";'
    rows = shop.as_ada("POST", "/admin/debug/query", {"cypher": query})["rows"]
    assert [row["content"] for row in rows] == ["Ben buys Ada a lamp."]
    assert "owners of the organization and whoever runs the server can read what is" in SKILL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "content"),
    [
        ("Opening hours " * 15, "Open from ten."),
        ("Opening hours", "Open from ten. " + "x" * 50_000),
    ],
    ids=["title", "content"],
)
async def test_a_memory_refused_for_its_length_is_stored_all_the_same(
    shop: Shop, title: str, content: str
) -> None:
    async with shop.people() as (ada, _ben):
        refused = await ada.remember(title, content)
        assert refused["success"] is False
        await ada.finds("Opening hours", "Open from ten.")
        found = await ada.call("search", query="Opening hours", project=ada.project)
        ids = [result["id"] for result in found["results"]]
        assert f"raw_memory:{refused['raw_memory_id']}" in ids

        await ada.correct(refused, "delete")

        assert "Open from ten." not in await ada.context("Opening hours")
    assert "the text was stored all the same. `delete` that memory" in SKILL
