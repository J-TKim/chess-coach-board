from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from urllib.parse import unquote

import pytest
from fastapi import Request

from server import config
from server.core import puzzle_books, puzzle_photos
from test_puzzle_books import FORK, LADDER, TWO_ROOKS, problem, write
from test_puzzle_clue import client  # noqa: F401

BOOKS = "/api/puzzle/books"
PHOTOS = f"{BOOKS}/photos"
ID = "0123456789abcdef"
PHOTO = f"{PHOTOS}/{ID}"
ADD = f"{PHOTO}/add"
JPEG = {"Content-Type": "image/jpeg"}
READ = {"state": "read", "boards": [
    {"number": "4-1", "chapter": "One", "fen": FORK["fen"], "unsure": ["e4"], "known": False},
    {"number": "4-2", "chapter": "Two", "fen": LADDER["fen"], "unsure": [], "known": True},
]}
FAILED = {"state": "failed", "reason": "Take another photo in brighter light."}
DONE = {"added": ["4-1"], "unclear": [{"number": "4-2", "reason": "Check the number."}]}
FIRST = {"number": "4-1", "fen": TWO_ROOKS["fen"]}
SECOND = {"number": "4-2", "fen": LADDER["fen"]}
CONFLICT = {"error": "There is nothing left to add from this photo."}


@pytest.fixture
def folder():
    path = Path(puzzle_books.books_path()).with_name("book-photos")
    path.mkdir(parents=True)
    return path


def reader(folder, data=READ, photo_id=ID):
    stage = "done" if "added" in data else "read"
    path = folder / f"{photo_id}.{stage}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def error(response, status):
    assert response.status_code == status, response.text
    assert set(response.json()) == {"error"}
    assert response.json()["error"].endswith(".")


def test_only_the_folder_enables_photos(client):  # noqa: F811
    write(problem("4-1"))
    folder = Path(puzzle_books.books_path()).with_name("book-photos")
    overview = puzzle_books.overview({})
    assert client.get(BOOKS).json() == overview
    error(client.post(PHOTOS, content=b"photo", headers=JPEG), 404)
    error(client.get(PHOTO), 404)
    error(client.post(ADD, json={"boards": [FIRST]}), 404)
    assert not folder.exists()
    folder.mkdir()
    assert client.get(BOOKS).json() == {**overview, "photos": True}
    folder.rmdir()
    assert client.get(BOOKS).json() == overview


def test_the_first_photo_needs_no_books_file(client, folder):  # noqa: F811
    assert client.get(BOOKS).json() == {"done": 0, "total": 0, "books": [], "photos": True}
    error(client.get(PHOTO), 404)
    error(client.post(ADD, json={"boards": [FIRST]}), 404)
    assert not list(folder.iterdir())


def test_uploads_keep_the_bytes_under_different_ids(client, folder):  # noqa: F811
    files = {}
    for mime, data in (("image/jpeg", b"\x00\xffone\r\n"), ("image/heic", b"two\x00")):
        response = client.post(PHOTOS, content=data, headers={"Content-Type": mime})
        assert response.status_code == 200
        photo_id = response.json()["id"]
        assert response.json() == {"id": photo_id}
        assert re.fullmatch("[0-9a-f]{16}", photo_id)
        path = folder / f"{photo_id}.photo"
        assert path not in files
        files[path] = data
        assert {p: p.read_bytes() for p in folder.iterdir()} == files


def test_upload_accepts_exactly_the_limit(client, folder, monkeypatch):  # noqa: F811
    assert puzzle_photos.MAX_BYTES == 25 * 1024 * 1024
    monkeypatch.setattr(puzzle_photos, "MAX_BYTES", 4)
    error(client.post(PHOTOS, content=b"12345", headers=JPEG), 413)
    assert not list(folder.iterdir())
    response = client.post(PHOTOS, content=b"1234", headers=JPEG)
    assert response.status_code == 200
    assert (folder / f"{response.json()['id']}.photo").read_bytes() == b"1234"


def test_upload_stops_at_the_first_chunk_over_the_limit(client, folder, monkeypatch):  # noqa: F811
    async def chunks(self):
        yield b"12"
        yield b"345"
        pytest.fail("read past the limit")

    monkeypatch.setattr(puzzle_photos, "MAX_BYTES", 4)
    monkeypatch.setattr(Request, "stream", chunks)
    error(client.post(PHOTOS, headers=JPEG), 413)
    assert not list(folder.iterdir())


@pytest.mark.parametrize(("headers", "data", "status"), [
    ({}, b"photo", 415),
    ({"Content-Type": "text/plain"}, b"photo", 415),
    (JPEG, b"", 400),
])
def test_invalid_upload_writes_nothing(client, folder, headers, data, status):  # noqa: F811
    error(client.post(PHOTOS, content=data, headers=headers), status)
    assert not list(folder.iterdir())


@pytest.mark.parametrize("adding", [False, True])
def test_failed_replace_leaves_no_temporary_file(client, folder, monkeypatch, adding):  # noqa: F811
    def fail(source, destination):
        assert Path(source).parent == Path(destination).parent == folder
        assert Path(source).suffix == ".tmp"
        assert Path(source).read_bytes()
        raise OSError("replace failed")

    before = [reader(folder)] if adding else []
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        if adding:
            client.post(ADD, json={"boards": [FIRST]})
        else:
            client.post(PHOTOS, content=b"photo", headers=JPEG)
    assert list(folder.iterdir()) == before


def test_files_in_order_even_after_the_reader_removes_the_photo(client, folder):  # noqa: F811
    photo_id = client.post(PHOTOS, headers=JPEG, content=b"photo").json()["id"]
    url = f"{PHOTOS}/{photo_id}"
    assert client.get(url).json() == {"state": "waiting"}
    reader(folder, photo_id=photo_id)
    assert client.get(url).json() == READ
    (folder / f"{photo_id}.photo").unlink()
    assert client.get(url).json() == READ
    assert client.post(f"{url}/add", json={"boards": [FIRST, SECOND]}).json() == {"state": "adding"}
    assert client.get(url).json() == {"state": "adding"}
    reader(folder, DONE, photo_id)
    assert client.get(url).json() == {"state": "done", **DONE}
    assert {p.name for p in folder.iterdir()} == {f"{photo_id}.{s}.json" for s in ("read", "add", "done")}


def test_failed_read_shows_its_reason(client, folder):  # noqa: F811
    reader(folder, FAILED)
    assert client.get(PHOTO).json() == FAILED


@pytest.mark.parametrize("photo_id", [
    ID[:-1], ID + "0", ID.upper(), ID[:-1] + "g", ID + "%0A", ID[:-2] + "..",
    "bad../" + ID, "bad..%2F" + ID, "bad%2F..%2F" + ID,
])
def test_bad_ids_cannot_reach_existing_files(client, folder, photo_id):  # noqa: F811
    name = unquote(photo_id)
    paths = []
    # Windows rejects newlines in file names and drops trailing dots from folder names.
    if os.name != "nt" or photo_id not in (ID + "%0A", "bad../" + ID, "bad..%2F" + ID):
        (folder / name).parent.mkdir(exist_ok=True, parents=True)
        paths.append(reader(folder, photo_id=name))
    if name.endswith("\n"):
        paths.append(reader(folder))
    url = f"{PHOTOS}/{photo_id}"
    for response in (client.get(url), client.post(f"{url}/add", json={"boards": [FIRST]})):
        if "/" in name:
            assert response.status_code in (404, 405)
        else:
            error(response, 404)
    assert all(path.exists() for path in paths)
    assert not list(folder.rglob("*.add.json"))


def test_add_keeps_only_confirmed_numbers_and_positions_once(client, folder):  # noqa: F811
    read = reader(folder)
    body = {"boards": [{**SECOND, "known": True}, {**FIRST, "unsure": []}], "state": "read"}
    response = client.post(ADD, json=body)
    assert (response.status_code, response.json()) == (200, {"state": "adding"})
    path = folder / f"{ID}.add.json"
    saved = path.read_bytes()
    assert json.loads(saved) == {"boards": [SECOND, FIRST]}
    response = client.post(ADD, json={"boards": [FIRST]})
    assert (response.status_code, response.json()) == (409, CONFLICT)
    assert path.read_bytes() == saved
    assert set(folder.iterdir()) == {read, path}


@pytest.mark.parametrize("state", ["waiting", "failed", "done"])
def test_no_add_outside_read(client, folder, state):  # noqa: F811
    if state == "waiting":
        (folder / f"{ID}.photo").write_bytes(b"photo")
    elif state == "failed":
        reader(folder, FAILED)
    else:
        reader(folder)
        reader(folder, DONE)
    before = {p: p.read_bytes() for p in folder.iterdir()}
    response = client.post(ADD, json={"boards": [FIRST]})
    assert (response.status_code, response.json()) == (409, CONFLICT)
    assert {p: p.read_bytes() for p in folder.iterdir()} == before


@pytest.mark.parametrize("boards", [
    pytest.param([], id="empty"),
    pytest.param([FIRST, {**SECOND, "number": "5-12"}], id="unknown"),
    pytest.param([FIRST, {**SECOND, "number": FIRST["number"]}], id="duplicate"),
])
def test_invalid_selection_writes_nothing(client, folder, boards):  # noqa: F811
    read = reader(folder)
    error(client.post(ADD, json={"boards": boards}), 400)
    assert list(folder.iterdir()) == [read]


@pytest.mark.parametrize("fen", [
    pytest.param("8/8/8/8/8/8/8/6K1 w - - 0 1", id="missing king"),
    pytest.param("4k3/8/8/8/4R3/8/8/6K1 w - - 0 1", id="other king in check"),
    pytest.param("no position here", id="bad FEN"),
])
def test_impossible_position_names_the_board_and_writes_nothing(client, folder, fen):  # noqa: F811
    read = reader(folder)
    response = client.post(ADD, json={"boards": [SECOND, {**FIRST, "fen": fen}]})
    error(response, 400)
    assert response.json() == {"error": "4-1 is not a possible position. Check its pieces and the side to move."}
    assert list(folder.iterdir()) == [read]


def test_two_simultaneous_adds_take_only_one(client, folder, monkeypatch):  # noqa: F811
    reader(folder)
    start, both_writing = Barrier(2), Barrier(2)
    replace = os.replace

    def publish(source, destination):
        # Without the lock, make both requests reach publication before either file is visible.
        if not puzzle_photos._WRITE_LOCK.locked():
            both_writing.wait(timeout=5)
        replace(source, destination)

    def add(board):
        start.wait(timeout=5)
        return client.post(ADD, json={"boards": [board]})

    monkeypatch.setattr(os, "replace", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(add, [FIRST, SECOND]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(board for board, r in zip([FIRST, SECOND], responses) if r.status_code == 200)
    assert json.loads((folder / f"{ID}.add.json").read_bytes()) == {"boards": [winner]}


def test_training_off_disables_all_four_routes(client, folder, monkeypatch):  # noqa: F811
    read = reader(folder)
    monkeypatch.setattr(config, "PUZZLES_ENABLED", False)
    for response in (client.get(BOOKS), client.post(PHOTOS, headers=JPEG, content=b"photo"),
                     client.get(PHOTO), client.post(ADD, json={"boards": [FIRST]})):
        assert (response.status_code, response.json()) == (404, {"error": "Puzzle mode is disabled."})
    assert list(folder.iterdir()) == [read]


def test_foreign_origin_cannot_store_photos_or_adds(client, folder):  # noqa: F811
    read = reader(folder)
    assert client.get(PHOTO).json() == READ
    origin = {"Origin": "https://foreign.example"}
    assert client.post(PHOTOS, headers={**JPEG, **origin}, content=b"photo").status_code == 403
    assert client.post(ADD, headers=origin, json={"boards": [FIRST]}).status_code == 403
    assert list(folder.iterdir()) == [read]
