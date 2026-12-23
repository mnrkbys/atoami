// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
//
// The script the cyberchef.bake job runs under Node.js (docs/mcp/06-evidence-access.md「CyberChef」, ADR-0183).
//
// Three modes:
//
//   node cyberchef_runner.mjs --version <install directory>
//       The launch check of `setup-tools install --tool cyberchef`: load the installed CyberChef, bake one operation, print its version.
//
//   node cyberchef_runner.mjs --operations <install directory>
//       The operations the installed CyberChef's Node API can run in a recipe, as JSON: {"cyberchef": <version>, "operations": {<name
//       as the Node API compares it>: <the name CyberChef shows>}, "file_lists": [<the names of those whose output is a list of files>], "choices": {<the same name>: [{"index", "name", "values"}]} for the arguments that take one of a fixed list of strings}. atoami/runners/files/cyberchef_operations.json is this
//       output for the pinned version; a test compares the two, so a new version cannot go in without it being looked at again.
//
//   node --permission ... cyberchef_runner.mjs --bake <request file> <install directory>
//       The job. The request file (JSON, in the job directory) holds the recipe, the canonical names of its operations and the names of
//       the input, output and result files beside it. The recipe is run one operation at a time (bake() is asynchronous in CyberChef
//       11.5.0 and 11.6.0), the size of each output is measured as the bytes it would be written as, by the type of the dish and without changing
//       it, and checked against max_output_bytes, and the run stops as soon as one passes it. The result file says how the run ended
//       and which versions ran it. A failure is the operation's name, the kind of error and CyberChef's own sentence whole (it can quote the
//       input or an argument); the worker takes the server's paths out of the sentence and keeps it in job.json, not in a record. Node.js's
//       diagnostics and the stack go to standard error, which the worker keeps in the job directory and never returns. The output is written
//       only into the request's output directory: one file, or for a recipe that ends in a list of files (a derivation) one numbered file per
//       item with the names CyberChef gave them, which the worker alone turns into paths.
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

// The Dish types a text output can have (CyberChef's Dish.enumLookup names); every other type is bytes.
const TEXT_TYPES = new Set(["string", "number", "html", "JSON", "BigNumber"]);

const [, , mode, first, second] = process.argv;

async function loadChef(installDir) {
  const root = path.join(installDir, "node_modules", "cyberchef");
  const { version } = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8"));
  const chef = (await import(pathToFileURL(path.join(root, "src", "node", "index.mjs")).href)).default;
  return { chef, version };
}

async function launchCheck(installDir) {
  const { chef, version } = await loadChef(installDir);
  const out = await chef.bake("a", [{ op: "To Hex", args: ["None", 0] }]);
  if (String(out) !== "61") {
    console.error(`CyberChef ${version} loaded but baked ${JSON.stringify(String(out))} for To Hex("a"), not "61"`);
    process.exit(1);
  }
  console.log(`cyberchef ${version}`);
}

// How the Node API compares operation names (apiUtils.sanitise): without spaces, dots, dashes and slashes, in lower case.
const sanitise = (name) => name.replace(/[/\s.-]/g, "").toLowerCase();

async function listOperations(installDir) {
  const { version } = await loadChef(installDir);
  const root = path.join(installDir, "node_modules", "cyberchef");
  const configured = JSON.parse(readFileSync(path.join(root, "src", "core", "config", "OperationConfig.json"), "utf8"));
  const shown = new Map(Object.keys(configured).map((name) => [sanitise(name), name]));
  const { operations } = await import(pathToFileURL(path.join(root, "src", "node", "index.mjs")).href);
  const roster = {};
  for (const operation of [...operations].sort((a, b) => sanitise(a.opName).localeCompare(sanitise(b.opName)))) {
    // A flow-control operation is refused by the Node API's recipe (NodeRecipe._validateIngredient).
    if (operation.flowControl) continue;
    roster[sanitise(operation.opName)] = shown.get(sanitise(operation.opName)) ?? operation.opName;
  }
  // The operations whose output is a list of files. Only the operation's own class says so (OperationConfig.json shows them as html).
  const classes = await import(pathToFileURL(path.join(root, "src", "core", "operations", "index.mjs")).href);
  const fileLists = Object.values(classes)
    .map((Operation) => new Operation())
    .filter((operation) => operation.outputType === "List<File>")
    .map((operation) => sanitise(operation.name))
    .sort();
  // The arguments that take one of a fixed list of strings (type option; argSelector, whose choices are the entries' names), by position in
  // the operation's args: CyberChef compares them with ===, so a number where a string is listed (SHA2's 256 for "256") matches none of the
  // choices, and the operation does something else without an error. A list's subheadings ("[Basic]") are not choices.
  const choices = {};
  for (const key of Object.keys(roster)) {
    const args = configured[roster[key]]?.args ?? [];
    const fixed = [];
    args.forEach((arg, index) => {
      if (arg.type !== "option" && arg.type !== "argSelector") return;
      const values = arg.value.map((entry) => (typeof entry === "string" ? entry : entry.name)).filter((value) => !/^\[.*\]$/.test(value));
      fixed.push({ index, name: arg.name, values });
    });
    if (fixed.length) choices[key] = fixed;
  }
  console.log(JSON.stringify({ cyberchef: version, operations: roster, file_lists: fileLists, choices }, null, 1));
}

// The bytes a dish would be written as, which is its size here: text as UTF-8, binary as it is, by the dish's own type (a JSON dish
// holds an object or an array whatever its length is) and without converting the dish, which would change what the next operation gets.
function sizeOf(dish, type) {
  const value = dish.value;
  switch (type) {
    case "string":
    case "html":
      return Buffer.byteLength(String(value), "utf8");
    case "number":
    case "BigNumber":
      return Buffer.byteLength(String(value), "utf8");
    case "JSON":
      return Buffer.byteLength(JSON.stringify(value) ?? "", "utf8");
    case "ArrayBuffer":
      return value.byteLength;
    case "byteArray":
      return value.length;
    case "File":
      return Number(value.size ?? 0);
    case "List<File>":
      return value.reduce((sum, file) => sum + Number(file.size ?? 0), 0);
    default:
      return 0;
  }
}

// The worker takes the server's paths out and cuts the sentence to its own limit; this cap only bounds what travels in the result file.
const MAX_MESSAGE_CHARS = 100000;

// CyberChef's own sentence, whole, well formed and cut by code points (never by UTF-16 units, which can split a surrogate pair).
function sentence(error) {
  const text = String(error && error.message ? error.message : error);
  return Array.from(text.toWellFormed()).slice(0, MAX_MESSAGE_CHARS).join("");
}

// The kind of error (TypeError, OperationError, ...), the only part of it a finish record keeps.
function errorName(error) {
  const name = error && error.name;
  return typeof name === "string" && /^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(name) ? name : "Error";
}

function isAllocationFailure(error) {
  return error instanceof RangeError && /allocation|array length|buffer/i.test(String(error.message));
}

// A recipe that ends in a list of files. Its total size was checked against max_output_bytes as the dish was produced. An analysis never
// keeps the items, so nothing is written for it; a derivation gets each item as a numbered file and the names CyberChef gave them (the
// worker, not this script, decides what a name is as a path), unless the list has more items than max_output_files.
function writeList(dish, request, directory, finish) {
  const items = dish.value;
  const total = items.reduce((sum, file) => sum + Number(file.size ?? 0), 0);
  if (!request.write_list) {
    finish({ ok: true, type: "files", dish: "List<File>", size: total, count: items.length, files: [] });
    return;
  }
  if (items.length > request.max_output_files) {
    finish({ ok: false, kind: "too_many_files", count: items.length });
    return;
  }
  const names = items.map((file) => String(file.name ?? "").toWellFormed());
  const sizes = items.map((file) => Number(file.size ?? 0));
  const contents = dish.get("ArrayBuffer");
  const files = [];
  contents.forEach((content, index) => {
    writeFileSync(path.join(directory, request.output_dir, String(index)), Buffer.from(content));
    files.push({ index, name: names[index], size: sizes[index] });
  });
  finish({ ok: true, type: "files", dish: "List<File>", size: total, count: items.length, files });
}

async function bake(requestPath, installDir) {
  const request = JSON.parse(readFileSync(requestPath, "utf8"));
  const directory = path.dirname(requestPath);
  const { chef, version } = await loadChef(installDir);
  const tool = `CyberChef ${version} (Node.js ${process.version})`;
  const finish = (result) => writeFileSync(path.join(directory, request.result), JSON.stringify({ ...result, tool }));
  const input = readFileSync(path.join(directory, request.input));
  let current = input.buffer.slice(input.byteOffset, input.byteOffset + input.byteLength);
  let index = 0;
  try {
    for (index = 0; index < request.recipe.length; index += 1) {
      current = await chef.bake(current, [request.recipe[index]]);
      const produced = chef.Dish.enumLookup(current.type);
      const size = sizeOf(current, produced);
      if (size > request.max_output_bytes) {
        finish({ ok: false, kind: "too_large", size });
        return;
      }
      // A list of files cannot go on to another operation: the Node API would turn each file into one byte (Buffer.from on a list of
      // buffers) and the next operation would run on that. No operation of the pinned version takes a list, so it can only end a recipe.
      if (produced === "List<File>" && index < request.recipe.length - 1) {
        finish({ ok: false, kind: "list_in_the_middle", operation: request.operations?.[index] ?? "an operation", count: current.value.length });
        return;
      }
    }
    const type = chef.Dish.enumLookup(current.type);
    if (type === "List<File>") {
      writeList(current, request, directory, finish);
      return;
    }
    const text = TEXT_TYPES.has(type);
    const data = text ? Buffer.from(String(current.get("string")), "utf8") : Buffer.from(current.get("ArrayBuffer"));
    // The size that counts is the bytes about to be written, whatever the dish said of itself.
    if (data.length > request.max_output_bytes) {
      finish({ ok: false, kind: "too_large", size: data.length });
      return;
    }
    writeFileSync(path.join(directory, request.output_dir, request.output), data);
    finish({ ok: true, type: text ? "text" : "bytes", dish: type, size: data.length });
  } catch (error) {
    console.error(error && error.stack ? error.stack : String(error));
    if (isAllocationFailure(error)) {
      finish({ ok: false, kind: "memory" });
    } else {
      const operation = request.operations?.[index] ?? "the recipe";
      finish({ ok: false, kind: "error", operation, error_name: errorName(error), message: sentence(error) });
    }
  }
}

if (mode === "--version" && first) {
  await launchCheck(first);
} else if (mode === "--operations" && first) {
  await listOperations(first);
} else if (mode === "--bake" && first && second) {
  await bake(first, second);
} else {
  console.error("usage: node cyberchef_runner.mjs --version <dir> | --operations <dir> | --bake <request file> <dir>");
  process.exit(2);
}
