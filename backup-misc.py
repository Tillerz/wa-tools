#!/usr/bin/python3
version = 'Tillerz Misc Backup'

# --- requirements ----------------------------------------------------
# see https://github.com/Tillerz/wa-tools

import argparse
import requests
from wa_common import (
    BackupRun,
    build_api_url,
    build_request_headers,
    chdir_to_script_dir,
    ensure_dir,
    entity_timestamp,
    load_cfg_or_exit,
    rate_limiter_from_cfg,
    safe_fetch,
    select_one_or_exit,
    sort_by_id,
    stable_basename,
    world_paths_from_cfg,
)

GRANULARITY = 2

# The types that follow one pattern: a list call, then one read call for every entry (the
# list entries are thin). name -> (list path, read path, what the list belongs to).
# The list belongs to the "world" (the world id is sent) or to the "user" (the user id is sent,
# read with GET /identity; the entries then are not tied to a world).
# To back up another type of that pattern, add a line here and a folder in world_paths().
SIMPLE_TYPES = {
    "canvases": ("world/canvases", "canvas", "world"),
    "secrets": ("world/secrets", "secret", "world"),
    "blocktemplates": ("user/blocktemplates", "blocktemplate", "user"),
    "categories": ("world/categories", "category", "world"),
    "subscribergroups": ("world/subscribergroups", "subscribergroup", "world"),
    # These four are not in the published spec, but they work (checked 2026-11-23, 2026-11-29).
    "interactive_tables": ("world/interactive_tables", "interactive_table", "world"),
    "campaigns": ("world/campaigns", "campaign", "world"),
    "orgcharts": ("world/orgcharts", "orgchart", "world"),
    "calendars": ("world/calendars", "calendar", "world"),
    # From the spec of the Boromir API, patched by another WA user (checked 2026-12-02). The random generator
    # types and the custom article templates belong to the user. The world list of the custom article
    # templates gives the same entries as the user list, so only the user list is read.
    "boards": ("world/boards", "board", "world"),
    "boardposts": ("world/boardposts", "boardpost", "world"),
    "generators": ("user/generators", "generator", "user"),
    "routers": ("user/routers", "router", "user"),
    "generator_templates": ("user/templates", "template", "user"),
    "custom_article_templates": ("user/custom_article_templates", "custom_article_template", "user"),
}
# The types with children: a list of parents for the world, one read per parent, then for
# every parent a list of its children and one read per child.
# name -> (parent list path, parent read path, child list path, child read path,
#          name of the parent list in the file names, name of the children in the file names)
# The spec writes the variable paths with an underscore (variable_collection). The real API has
# none: /variablecollection answers, /variable_collection answers 404 (checked 2026-11-23).
NESTED_TYPES = {
    "variables": ("world/variablecollections", "variablecollection",
                  "variablecollection/variables", "variable", "variablecollections", "variables"),
    "blocks": ("world/blockfolders", "blockfolder",
               "blockfolder/blocks", "block", "blockfolders", "blocks"),
}
# The folders of the world. The list wants an entityType (the kind of thing that sits in the folder), the
# server does not check the value. Every record has its parent in "folderId" ("-1" is the top). The things
# in the folders (articles, images, ...) carry their folder in their own "folderId", so these records are
# the whole tree. They are saved apart (<world>/folders/<EntityType>/), no other backup is moved.
FOLDER_ENTITY_TYPES = ["Article", "Block", "Calendar", "Canvas", "Category", "Chronicle", "Image", "Manuscript",
                       "Map", "Notebook", "Secret", "Subscribergroup", "Timeline", "Variable"]
ALL_TYPES = list(SIMPLE_TYPES) + list(NESTED_TYPES) + ["folders"]
# Types whose list entries have an updateDate that is the same as the one of the single read (checked on
# all 96 categories and 10 secrets, 2026-11-23). An entry whose date is already in a saved file is not read
# again, unless --full. The other types have no dates in the list (null) and are always read.
SKIP_IF_UNCHANGED = {"categories", "secrets"}


parser = argparse.ArgumentParser(description="Backup canvases, secrets, categories, subscriber groups, interactive tables, campaigns, org charts, calendars, boards, board posts, random generators, routers and templates, custom article templates, folders, block templates, variable collections with their variables, and block folders with their blocks.")
parser.add_argument("--type", choices=ALL_TYPES, action="append", metavar="TYPE",
                    help=f"back up this type only; can be given several times (default: all of {', '.join(ALL_TYPES)})")
parser.add_argument("--parts", action="store_true",
                    help="block templates: also read every part of every template with GET /blocktemplatepart. "
                         "This is slow: one call per part (about 28,000 parts for 183 templates, about 8 hours). "
                         "Use it with --template.")
parser.add_argument("--template", metavar="TEMPLATE",
                    help="block templates: read only this one, given as its id or (part of) its title. Implies --type blocktemplates.")
parser.add_argument("--full", action="store_true",
                    help="read every entry again, also when the list says it did not change since the last run "
                         f"(only {', '.join(sorted(SKIP_IF_UNCHANGED))} are skipped otherwise)")
parser.add_argument("--settings", default="settings.cfg", metavar="FILE",
                    help="settings file to use (default: settings.cfg)")
args = parser.parse_args()
if args.template and args.type and "blocktemplates" not in args.type:
    parser.error("--template belongs to --type blocktemplates")
selected_types = args.type or (["blocktemplates"] if args.template else ALL_TYPES)

# main
chdir_to_script_dir(__file__)

cfg = load_cfg_or_exit(args.settings)
world_name = cfg['world_name']
world_id = cfg['world_id']
request_headers = build_request_headers(cfg, version)
api_url = build_api_url(cfg)
paths = world_paths_from_cfg(cfg)

try:
    for type_name in selected_types:
        ensure_dir(paths[type_name])
except OSError as error:
    print(f"Cannot create folders below {paths['root']}: {error}")
    raise SystemExit(1)

# --- action starts here ---------------------------------------------------

with requests.Session() as session:
    run = BackupRun(session, api_url, request_headers, rate_limiter_from_cfg(cfg), GRANULARITY)

    for type_name in selected_types:
        folder = paths[type_name]
        print(f"--- {type_name.upper()}")

        if type_name == "folders":
            # <folders>/all_folders_<EntityType>_<date>.json, folders in <folders>/<EntityType>/<name>_<date>.json
            for entity_type in FOLDER_ENTITY_TYPES:
                run.backup_children(f"folders {entity_type}", "world/folders", "folder", world_id, folder,
                                    f"all_folders_{entity_type}", children_folder=folder / entity_type,
                                    skip_if_empty=True, list_body={"entityType": entity_type})
            continue

        if type_name in SIMPLE_TYPES:
            list_path, read_path, belongs_to = SIMPLE_TYPES[type_name]
            owner_id = world_id if belongs_to == "world" else safe_fetch("user id", None, run.user_id)
            if owner_id is None:
                continue
            # list in <type>/all_<type>_<date>.json, entries in <type>/<name>_<date>.json
            extra = {}
            templates = []   # (file name, parts) of the block templates that were read, for --parts
            if type_name == "blocktemplates":
                if args.template:
                    extra["pick"] = lambda entries: select_one_or_exit(entries, args.template, "block template")
                if args.parts:
                    extra["on_read"] = lambda entry, base, data: templates.append((base, data.get("parts") or []))
            run.backup_children(type_name, list_path, read_path, owner_id, folder,
                                f"all_{type_name}", children_folder=folder,
                                skip_unchanged=type_name in SKIP_IF_UNCHANGED and not args.full, **extra)
            # the parts of each template: <type>/<template>_parts/<part>_<date>.json
            for template_base, parts in templates:
                parts_folder = folder / f"{template_base}_parts"
                used = {}
                for part in sort_by_id(parts):
                    if not part.get("id"):
                        continue
                    part_base = stable_basename(part, used)
                    data = run.read(f"{type_name} {template_base}: part {part_base}", "blocktemplatepart", part["id"])
                    if data is not None:
                        run.save(parts_folder, part_base, data, entity_timestamp(data, run.run_stamp))
                if parts:
                    print(f"    {template_base}_parts: {len(parts)}")
            continue

        # the parents (variable collections, block folders), and the children of each parent
        parent_list, parent_read, child_list, child_read, parent_name, child_name = NESTED_TYPES[type_name]
        parents = run.backup_children(parent_name, parent_list, parent_read, world_id, folder,
                                      f"all_{parent_name}", children_folder=folder)
        for parent, base in parents:
            run.backup_children(parent_name, child_list, child_read, parent["id"], folder,
                                f"{base}_{child_name}")

    run.print_summary("types")
