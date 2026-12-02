#!/usr/bin/python3

from collections import deque
from datetime import datetime
from glob import escape as glob_escape
import json
import os
from pathlib import Path
import re
import requests
import time
import unicodedata
from urllib.parse import quote

TEXT_ENCODING = "utf-8"
PAGESIZE = 50
# a file name is limited to 255 bytes; the id and the date are added to the name of an entity
MAX_NAME_BYTES = 150
# Windows does not allow these as the name of a file or a folder, also not with an ending (CON.txt)
WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
# the date in the name of a saved version, the only form that entity_timestamp accepts
STAMP_FORMAT = re.compile(r"\d{4}-\d\d-\d\d_\d{6}")
# matches the "_YYYY-MM-DD_HHMMSS.json" suffix of a saved version, and nothing else
STAMP_GLOB = "_[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9].json"

# labels of API calls that failed, printed as a summary at the end
warnings = []


def read_text(path):
    return Path(path).read_text(encoding=TEXT_ENCODING)


def write_text(path, content):
    Path(path).write_text(content, encoding=TEXT_ENCODING)


def read_json(path):
    return json.loads(read_text(path))


def write_json(path, data, compact=False, indent=None):
    kwargs: dict = {"ensure_ascii": False}
    if compact:
        kwargs["separators"] = (",", ":")
    elif indent is not None:
        kwargs["indent"] = indent
    Path(path).write_text(json.dumps(data, **kwargs), encoding=TEXT_ENCODING)


def load_cfg(path):
    cfg = {}
    with open(path, "r", encoding=TEXT_ENCODING) as myfile:
        for line in myfile:
            line = line.strip()
            if not line.startswith("#"):
                name, var = line.partition("=")[::2]
                cfg[name.strip()] = str(var.strip())
    return cfg


def load_cfg_or_exit(path="settings.cfg"):
    try:
        return load_cfg(path)
    except FileNotFoundError:
        print(f"Error: The file {path} was not found.")
        raise SystemExit(1)
    except IOError:
        print(f"Error: The file {path} could not be read.")
        raise SystemExit(1)


def sanitize_filename_component(value):
    """A text that is safe as one part of a file name, on Linux and Windows. Names come from the
    API, and anybody who can write in a world can choose them, so they may hold anything.

    - / and \\ become -. (The old rule kept only the text after the last separator: the title
      bow ("/baʊ/") - front part of the ship  became  ) - front part of the ship.)
      The result never has a path separator, so a name can not point to another folder.
    - < > : " | ? * are removed, as before (Windows does not allow them).
    - control characters, invisible format characters (a zero width space, the right-to-left
      override that fakes a file ending) and lone surrogates (they break .encode) are removed.
    - spaces at the start and the end are removed. Dots, dashes and spaces at the start are removed
      too: a leading dot makes a hidden file, a leading dash looks like an option to a command.
      Dots and spaces at the end are removed: Windows drops them.
    - a name that is empty after that (for example . or .., which would be the parent folder) is
      empty, and the callers take another name (the id).
    - a name that Windows reserves for a device (CON, NUL, COM1, ...) gets an _ at the end.
    - more than MAX_NAME_BYTES bytes (UTF-8) are cut, not in the middle of a character.
    These stay, they are valid on Linux and Windows: ' % & [ ] ( ) , ; and non-ASCII letters.
    """
    text = "" if value is None else str(value)
    text = text.replace("/", "-").replace("\\", "-")
    text = "".join(ch for ch in text if ch not in '<>:"|?*' and unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
    text = text.strip().lstrip(". -").rstrip(". ")
    if len(text.encode("utf-8")) > MAX_NAME_BYTES:
        text = text.encode("utf-8")[:MAX_NAME_BYTES].decode("utf-8", errors="ignore").strip().rstrip(". ")
    if text.split(".")[0].strip().upper() in WINDOWS_DEVICE_NAMES:
        text += "_"
    return text


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def chdir_to_script_dir(file_path):
    os.chdir(Path(file_path).resolve().parent)


def world_paths(world_name, root_folder=None, work_folder=None, backup_folder=None):
    """All data folders of a world. There are two places:

    - the backup folder: what the backup scripts download (the articles, maps, manuscripts, ...,
      the world, and the list of articles). It is backup_folder, or root_folder/<world_name>, or,
      if neither is set, data/<world_name>/ next to the scripts (git ignores data/).
    - the work folder: the working data of the article flow, edit, deploy and text-export.
      It is work_folder. If that is not set, it is the backup folder.

    backup_folder and work_folder are the exact folders, nothing is added to them.
    root_folder is the older setting: the folder that holds the folder of the world."""
    if backup_folder:
        root = Path(backup_folder).expanduser()
    elif root_folder:
        root = Path(root_folder).expanduser() / world_name
    else:
        root = Path(__file__).resolve().parent / "data" / world_name
    work = Path(work_folder).expanduser() if work_folder else root
    return {
        "root": root,
        "articles": root / "articles",
        "edit": work / "edit",
        "deploy": work / "deploy",
        "text-export": work / "text-export",
        "maps": root / "maps",
        "manuscripts": root / "manuscripts",
        "notebooks": root / "notebooks",
        "timelines": root / "timelines",
        "canvases": root / "canvases",
        "secrets": root / "secrets",
        "variables": root / "variables",
        "blocks": root / "blocks",
        "blocktemplates": root / "blocktemplates",
        "categories": root / "categories",
        "images": root / "images",
        "world": root / "world",
        "subscribergroups": root / "subscribergroups",
        "interactive_tables": root / "interactive_tables",
        "campaigns": root / "campaigns",
        "orgcharts": root / "orgcharts",
        "calendars": root / "calendars",
        "histories": root / "histories",
        "boards": root / "boards",
        "boardposts": root / "boardposts",
        "generators": root / "generators",
        "routers": root / "routers",
        "generator_templates": root / "generator_templates",
        "custom_article_templates": root / "custom_article_templates",
        "folders": root / "folders",
    }


def world_paths_from_cfg(cfg):
    """world_paths() with the folder settings of settings.cfg."""
    return world_paths(cfg["world_name"], cfg.get("root_folder"), cfg.get("work_folder"), cfg.get("backup_folder"))


def parse_wa_datetime(raw):
    if not isinstance(raw, str) or raw == "":
        return None
    cleaned = raw.replace(".000000", "")
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_tags(value):
    if value is None:
        return []
    if isinstance(value, str):
        if value == "":
            return []
        return [part for part in value.split(",") if part != ""]
    return []


def format_tags(tags):
    return ",".join(tags)


def unique_preserve_order(values):
    seen = set()
    result = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def validate_single_comma_free_tag(value, label):
    if "," in value:
        raise ValueError(f"{label} may not contain commas.")


def build_request_headers(cfg, version):
    world_name = cfg["world_name"]
    return {
        "Content-Type": "application/json",
        "x-auth-token": cfg["x_auth_token"],
        "x-application-key": cfg["x_application_key"],
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " + version,
        "Referer": "https://www.worldanvil.com/w/" + world_name,
    }


def build_api_url(cfg):
    proxy_url = cfg.get("proxy", "")
    base_url = proxy_url if proxy_url != "" else "https://www.worldanvil.com"
    return base_url + "/api/external/boromir/"


def fetch_article(session, api_url, article_id, request_headers, granularity=3):
    endpoint = api_url + "article?id=" + article_id + "&granularity=" + str(granularity)
    response = session.get(endpoint, headers=request_headers)
    response.raise_for_status()
    return response.json()


def patch_article(session, api_url, article_id, payload, request_headers, timeout=60):
    endpoint = api_url + "article?id=" + article_id
    response = session.patch(
        endpoint, json=payload, headers=request_headers, timeout=timeout
    )
    response.raise_for_status()
    return response


def fetch_entity(session, api_url, path, entity_id, request_headers, granularity=2):
    endpoint = api_url + path + "?id=" + quote(str(entity_id), safe="") + "&granularity=" + str(granularity)
    response = session.get(endpoint, headers=request_headers)
    response.raise_for_status()
    return response.json()


def fetch_entity_list_page(
    session,
    api_url,
    path,
    entity_id,
    request_headers,
    granularity=2,
    limit=50,
    offset=0,
    extra_body=None,
):
    endpoint = api_url + path + "?id=" + quote(str(entity_id), safe="") + "&granularity=" + str(granularity)
    payload = {**(extra_body or {}), "limit": limit, "offset": offset}
    response = session.post(endpoint, json=payload, headers=request_headers)
    response.raise_for_status()
    return response.json()


class RateLimiter:
    """Allow at most <calls> requests per <seconds> seconds."""

    def __init__(self, calls=5, seconds=5):
        self.seconds = seconds
        self.times = deque(maxlen=calls)

    def wait(self):
        if len(self.times) == self.times.maxlen:
            elapsed = time.monotonic() - self.times[0]
            if elapsed < self.seconds:
                time.sleep(self.seconds - elapsed)
        self.times.append(time.monotonic())


def rate_limiter_from_cfg(cfg):
    return RateLimiter(int(cfg.get("rate_limit_calls") or 5),
                       int(cfg.get("rate_limit_seconds") or 5))


def entity_timestamp(data, fallback):
    """The updateDate of an entity as the date in a file name (2026-01-10_081500), or <fallback>.
    A date that does not have exactly this form is not used: it would become part of a path."""
    raw = data.get("updateDate")
    if isinstance(raw, dict):
        raw = raw.get("date")
    if not isinstance(raw, str) or raw == "":
        return fallback
    stamp = raw.replace(".000000", "").replace(" ", "_").replace(":", "")
    return stamp if STAMP_FORMAT.fullmatch(stamp) else fallback


def entity_basename(data, used):
    base = ""
    for key in ("slug", "title", "name"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() != "":
            base = sanitize_filename_component(value.strip())
            if base != "":
                break
    entity_id = sanitize_filename_component(data.get("id") or "")  # block and block folder ids are integers
    if base == "":
        base = entity_id or "unnamed"
    if used.get(base, entity_id) != entity_id:
        base = base + "_" + entity_id[:8]
    used[base] = entity_id
    return base


def newest_version(folder, base):
    files = sorted(Path(folder).glob(glob_escape(base) + STAMP_GLOB))
    return files[-1] if files else None


def without_volatile(value, nested=False):
    """A copy of <value> without the fields that change when nothing in the entity changed.

    Only the entity's own updateDate counts. The updateDate of anything inside it does not:
    every entity carries small copies of other entities (its world, its map, its parts, ...),
    and the updateDate of such a copy changes whenever anything in that other entity is edited.
    Compared as it is, every marker of a map would get a new version after each edit on the map.
    This is used to compare only; the file keeps the full data.

    A list is a list of entities (a list file), so the entries of a list that is not inside
    an entity keep their own updateDate."""
    if isinstance(value, dict):
        return {key: without_volatile(item, True) for key, item in value.items()
                if not (nested and key == "updateDate")}
    if isinstance(value, list):
        return [without_volatile(item, nested) for item in value]
    return value


def save_versioned(folder, base, data, timestamp, ignore=()):
    """Write <base>_<timestamp>.json, unless the newest saved version is identical.
    The change of a volatile field alone (see without_volatile) does not count.
    <ignore> names more top-level fields that do not count, for example statistics. The
    file keeps them."""
    target = Path(folder) / f"{base}_{timestamp}.json"
    if any(c in f"{base}{timestamp}" for c in "/\\") or target.resolve().parent != Path(folder).resolve():
        # the names are cleaned where they are made; this is the last check before a file is written.
        # A backslash is refused on Linux too, where it is only a character: on Windows it is a separator.
        print(f"    WARNING: not saved, the file name would leave the folder: {base!r} {timestamp!r}")
        warnings.append(f"unsafe file name {base!r}")
        return False
    ensure_dir(folder)
    previous = newest_version(folder, base)
    if previous is not None:
        def comparable(value):
            if isinstance(value, dict):
                value = {key: item for key, item in value.items() if key not in ignore}
            return without_volatile(value)
        try:
            if comparable(read_json(previous)) == comparable(data):
                return False
        except (OSError, ValueError):
            pass
    if target.exists():
        # the content changed, but the date did not (the entity was changed without a new
        # updateDate): do not overwrite the older version, name this one by the time of the run
        target = Path(folder) / f"{base}_{time.strftime('%Y-%m-%d_%H%M%S')}.json"
    write_json(target, data)
    return True


def entities_of(jdata):
    if isinstance(jdata, list):
        return jdata
    if isinstance(jdata, dict):
        if jdata.get("success") is False:
            return []
        entities = jdata.get("entities")
        if isinstance(entities, list):
            return entities
    return []


def fetch_all_pages(limiter, session, api_url, path, entity_id, request_headers, granularity=2,
                    max_items=None, extra_body=None):
    """Read a list endpoint page by page.

    The API can answer with fewer entries than the requested limit and still have
    more pages behind it, so a short page is not the end of the list. Only an empty
    page, or a page without a single new id, stops the loop.

    The next offset counts the entries that really came back, not the page size.
    Stepping by the page size would jump over everything the short page left out.

    With max_items, the loop stops as soon as that many entries are read, and asks for no
    more than it needs. Use it to try a list on a world with a lot of entries.
    With extra_body, these fields go into the body of every call (the folder list needs entityType).
    """
    items = []
    seen = set()
    offset = 0
    while True:
        limiter.wait()
        jdata = fetch_entity_list_page(
            session,
            api_url,
            path,
            entity_id,
            request_headers,
            granularity=granularity,
            limit=PAGESIZE if not max_items else min(PAGESIZE, max_items - len(items)),
            offset=offset,
            extra_body=extra_body,
        )
        page = entities_of(jdata)
        if not page:
            break
        added = 0
        for entry in page:
            entry_id = entry.get("id")
            if entry_id is not None:
                if entry_id in seen:
                    continue
                seen.add(entry_id)
            items.append(entry)
            added += 1
        if added == 0 or (max_items and len(items) >= max_items):
            break
        offset += len(page)
    return items[:max_items] if max_items else items


def safe_fetch(label, default, action):
    """Run one API call. On an API error, warn and carry on with the rest of the work."""
    try:
        return action()
    except requests.RequestException as error:
        print(f"    WARNING: {label} failed: {error}")
        warnings.append(label)
        return default


def sort_by_id(entities):
    return sorted(entities, key=lambda e: str(e.get("id") or ""))


def stable_basename(data, used):
    """File name that stays the same between runs: <slug or title>_<first 8 of id>.

    Titles are not unique (a manuscript can have three parts with the same title), and
    some entities have no update date. A name that depends on the id does not change
    between runs. If two entities of one list still end up with the same name (the
    same title and the same first 8 characters of the id), the second one gets its
    full id, so two entities can never share a file."""
    entity_id = sanitize_filename_component(data.get("id") or "")  # block and block folder ids are integers
    base = ""
    for key in ("slug", "title", "name"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() != "":
            base = sanitize_filename_component(value.strip())
            if base != "":
                break
    if entity_id == "":
        return base or "unnamed"
    name = (base + "_" if base else "") + entity_id[:8]
    if used.get(name, entity_id) != entity_id:
        name = (base + "_" if base else "") + entity_id
    used[name] = entity_id
    return name


class BackupRun:
    """One run of a backup script: the API connection, the rate limit, and the
    helpers that read entities and save them as versioned files."""

    def __init__(self, session, api_url, request_headers, limiter, granularity=2):
        self.session = session
        self.api_url = api_url
        self.request_headers = request_headers
        self.limiter = limiter
        self.granularity = granularity
        self.run_stamp = time.strftime("%Y-%m-%d_%H%M%S")
        self.start = time.monotonic()
        self.written = 0
        self.detail_calls = 0

    def save(self, folder, base, data, stamp):
        if save_versioned(folder, base, data, stamp):
            self.written += 1

    def user_id(self):
        """The id of the user that owns the API key (GET /identity). Some lists belong to the user,
        not to a world. Raises a requests exception if the call fails."""
        self.limiter.wait()
        response = self.session.get(self.api_url + "identity", headers=self.request_headers)
        response.raise_for_status()
        user_id = response.json().get("id")
        if not user_id:
            raise requests.RequestException("the API did not return a user id")
        return user_id

    def read(self, label, path, entity_id):
        """GET one entity. On an API error: warn, return None."""
        self.limiter.wait()
        data = safe_fetch(label, None, lambda: fetch_entity(
            self.session, self.api_url, path, entity_id, self.request_headers, self.granularity))
        if data is not None:
            self.detail_calls += 1
        return data

    def listing(self, label, path, parent_id, max_items=None, extra_body=None):
        """POST one list endpoint, all pages. On an API error: warn, return None.
        None is not the same as an empty list: a failed call must not be saved as
        "this entity has no children"."""
        return safe_fetch(label, None, lambda: fetch_all_pages(
            self.limiter, self.session, self.api_url, path, parent_id,
            self.request_headers, self.granularity, max_items, extra_body))

    def backup_children(self, label, list_path, read_path, parent_id, folder, list_name,
                        skip_if_empty=False, children_folder=None, max_items=None, pick=None, on_read=None,
                        skip_unchanged=False, list_body=None):
        """Save the list of the children of one entity, and every child itself.

        The list entries are thin: a part or a note in a list has little or no content,
        so every child is read once with its own GET. The list goes to
        <folder>/<list_name>_<date>.json, the children to
        <folder>/<list_name>/<name>_<date>.json, or to <children_folder>/<name>_<date>.json
        if that is given.
        With max_items, only that many entries are read from the list (and then each of them).
        With pick, a function that gets the list and returns the entries to read: the list file still
        has all entries, but only the picked ones are read. With on_read, a function that is called
        with (list entry, file base name, the data that was read) after every successful read.
        With skip_unchanged, an entry is not read again when the list gives it an updateDate and a file
        <name>_<that date>.json is saved already. Use it only for types whose list entries have an
        updateDate that is the same as the one of the single read (checked for images, categories, secrets).
        An entity that changes without a new updateDate is not noticed then; a run without it finds it.
        With list_body, fields that go into the body of the list call (the folders need entityType).
        With skip_if_empty, an empty list that was never saved before is not written
        and not printed (used for the beats: most parts have none).
        Returns [(list entry, file base name)], for the caller to go on with."""
        entries = self.listing(f"{label}: {list_name} list", list_path, parent_id, max_items, list_body)
        if entries is None:
            return []
        if entries or not skip_if_empty or newest_version(folder, list_name):
            self.save(folder, list_name, entries, self.run_stamp)
            print(f"    {list_name}: {len(entries)}")
        result = []
        used = {}
        names = {entry["id"]: stable_basename(entry, used) for entry in sort_by_id(entries) if entry.get("id")}
        target_folder = children_folder or folder / list_name
        skipped = 0
        for entry in sort_by_id(pick(entries) if pick else entries):
            if not entry.get("id"):
                continue
            base = names[entry["id"]]
            if skip_unchanged:
                stamp = entity_timestamp(entry, "")
                if stamp and (target_folder / f"{base}_{stamp}.json").is_file():
                    skipped += 1
                    result.append((entry, base))
                    continue
            data = self.read(f"{label}: {list_name} {base}", read_path, entry["id"])
            if data is not None:
                self.save(children_folder or folder / list_name, base, data,
                          entity_timestamp(data, self.run_stamp))
                if on_read:
                    on_read(entry, base, data)
            result.append((entry, base))
        if skipped:
            print(f"      {skipped} of {len(entries)} not read again: the date in the list is the one of the saved file")
        return result

    def print_summary(self, incomplete):
        """Print the end of a run. <incomplete> names what a failed call leaves
        incomplete, for example "manuscripts"."""
        print(f"Wrote {self.written} files, {self.detail_calls} detail requests.")
        if warnings:
            print(f"{len(warnings)} API calls failed, these {incomplete} are incomplete:")
            for label in warnings:
                print(f"  {label}")
        minutes, seconds = divmod(int(time.monotonic() - self.start), 60)
        print(f"Elapsed time: {minutes}m {seconds:02d}s")


def select_entities(entities, query):
    """Find the entities that the user asked for, by uuid, slug or title.
    An exact match wins over a partial one."""
    wanted = query.strip().lower()

    def field(entity, key):
        return str(entity.get(key) or "").strip().lower()

    by_id = [e for e in entities if field(e, "id") == wanted]
    if by_id:
        return by_id
    exact = [e for e in entities if wanted in (field(e, "slug"), field(e, "title"))]
    if exact:
        return exact
    return [e for e in entities if wanted in field(e, "title") or wanted in field(e, "slug")]


def select_one_or_exit(entities, query, kind):
    """Return a one-entry list for the entity the user asked for. Stop the script
    if nothing matches or if the query is not precise enough."""
    selected = select_entities(entities, query)
    if not selected:
        print(f"No {kind} matches '{query}'. Use the {kind} uuid or a part of its title.")
        raise SystemExit(1)
    if len(selected) > 1:
        print(f"'{query}' matches {len(selected)} {kind}s, please be more precise:")
        for entry in selected:
            print(f"  {entry.get('title')}  ({entry.get('id')})")
        raise SystemExit(1)
    print(f"Backing up 1 {kind}: {selected[0].get('title')}")
    return selected


writing_fields = (
    "title",
    "subheading",
    "snippet",
    "excerpt",
    "pronunciation",
    "content",
    "fullfooter",
    "sidepanelcontenttop",
    "sidepanelcontent",
    "sidebarcontentbottom",
    "sidebarcontent",
)


def load_all_json_articles(json_folder):
    results = []
    for path in sorted(Path(json_folder).glob("*.json")):
        try:
            data = read_json(path)
        except Exception as error:
            print(f"Warning: skipped invalid json {path.as_posix()}: {error}")
            continue
        slug = data.get("slug")
        if not isinstance(slug, str) or slug == "":
            continue
        update_obj = data.get("updateDate")
        update_raw = update_obj.get("date") if isinstance(update_obj, dict) else None
        update_date = parse_wa_datetime(update_raw)
        source_mtime = path.stat().st_mtime
        results.append((data, path, update_date, source_mtime))
    return results


def matches_title(jdata, query, case_sensitive):
    title = jdata.get("title") or ""
    if not case_sensitive:
        return query.lower() in title.lower()
    return query in title


def matches_slug(jdata, query, case_sensitive):
    slug = jdata.get("slug") or ""
    if not case_sensitive:
        return query.lower() in slug.lower()
    return query in slug


def matches_text(jdata, query, case_sensitive):
    for field in writing_fields:
        value = jdata.get(field)
        if not isinstance(value, str) or value == "":
            continue
        if not case_sensitive:
            if query.lower() in value.lower():
                return True
        else:
            if query in value:
                return True
    return False


def matches_tags(jdata, required_tags):
    article_tags = set(parse_tags(jdata.get("tags")))
    return set(required_tags).issubset(article_tags)


def matches_type(jdata, entity_type, case_sensitive):
    entity_class = jdata.get("entityClass") or ""
    if not case_sensitive:
        return entity_type.lower() == entity_class.lower()
    return entity_type == entity_class


def matches_state(jdata, state, case_sensitive):
    article_state = jdata.get("state") or ""
    if not case_sensitive:
        return state.lower() == article_state.lower()
    return state == article_state


def load_latest_json_by_slug(json_folder, require_article_id=False):
    latest_by_slug = {}
    for path in sorted(Path(json_folder).glob("*.json")):
        try:
            data = read_json(path)
        except Exception as error:
            print(f"Warning: skipped invalid json {path.as_posix()}: {error}")
            continue

        slug = data.get("slug")
        if not isinstance(slug, str) or slug == "":
            continue

        if require_article_id:
            article_id = data.get("id")
            if not isinstance(article_id, str) or article_id == "":
                continue

        update_obj = data.get("updateDate")
        update_raw = update_obj.get("date") if isinstance(update_obj, dict) else None
        update_date = parse_wa_datetime(update_raw)
        source_mtime = path.stat().st_mtime

        current = latest_by_slug.get(slug)
        if current is None:
            latest_by_slug[slug] = (data, path, update_date, source_mtime)
            continue

        current_key = (
            current[2] if current[2] is not None else datetime.min,
            current[3],
        )
        new_key = (
            update_date if update_date is not None else datetime.min,
            source_mtime,
        )
        if new_key >= current_key:
            latest_by_slug[slug] = (data, path, update_date, source_mtime)

    return latest_by_slug
