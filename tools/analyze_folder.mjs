#!/usr/bin/env node
// Command-line wrapper around the same algorithm the web page uses.
//   node tools/analyze_folder.mjs <folder> [--threshold 0.85] [--keep newest] [--shingle 3] [--csv out.csv] [--json out.json]
// Reads only plain text, Markdown, HTML, CSV and JSON (PDF and DOCX need the browser libraries).
import { writeFile } from 'node:fs/promises';
import { findDuplicates, toKeepListCsv, toReportJson } from '../src/dedup.js';
import { loadDocs } from './corpus.mjs';

const args = process.argv.slice(2);
const folder = args.find((a) => !a.startsWith('--') && !args[args.indexOf(a) - 1]?.startsWith('--'));
const opt = (name, dflt) => {
  const i = args.indexOf('--' + name);
  return i >= 0 ? args[i + 1] : dflt;
};
if (!folder) {
  console.error('usage: node tools/analyze_folder.mjs <folder> [--threshold 0.85] [--keep newest|oldest|largest|shortest] [--shingle 3] [--csv file] [--json file]');
  process.exit(2);
}
const docs = await loadDocs(folder);
const report = findDuplicates(docs, {
  threshold: Number(opt('threshold', 0.85)),
  keepRule: opt('keep', 'newest'),
  shingleSize: Number(opt('shingle', 3)),
});
if (opt('csv')) await writeFile(opt('csv'), toKeepListCsv(report, docs));
if (opt('json')) await writeFile(opt('json'), toReportJson(report));
if (!opt('json') && !opt('csv')) process.stdout.write(toReportJson(report));
else console.log(`${report.summary.files} files, ${report.summary.groups} groups, ${report.summary.removableFiles} removable`);
