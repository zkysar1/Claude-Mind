#!/usr/bin/env node
'use strict';
/*
 * commons-screen-fuzz.cjs: the gateway half of the differential fuzz of commons_screen.py.
 *
 * commons_screen_fuzz.py generates patterns and writes them one JSON object per line. This
 * tool runs the REAL compiled gate over every line and writes one JSON array per line, in
 * the same order: [pass, reasons], exactly what leakageTest returns. The Python half runs
 * its port over the same lines and compares the two answers exactly.
 *
 * USAGE (node 18+; the dist directory holds privacyGate.js, lift-residuals.js, scrub.js):
 *   node commons-screen-fuzz.cjs --dist <gateway dist/engine> --in <patterns.jsonl> --out <answers.jsonl>
 *   node commons-screen-fuzz.cjs --dist <gateway dist/engine> --in <text.jsonl> --out <nfkc.jsonl> --mode nfkc
 * The nfkc mode reads one JSON string per line and writes its NFKC form: the Python half uses it to
 * keep out of the generated text any character this runtime and Python's unicodedata normalise
 * differently (a known limit of the port, not a defect the fuzz should keep rediscovering).
 */

const fs = require('fs');
const path = require('path');

function arg(name) {
  const i = process.argv.indexOf(name);
  return i < 0 ? null : process.argv[i + 1];
}

const dist = arg('--dist');
const input = arg('--in');
const output = arg('--out');
const mode = arg('--mode') || 'leakage';
if (!dist || !input || !output || !['leakage', 'nfkc'].includes(mode)) {
  throw new Error('usage: node commons-screen-fuzz.cjs --dist <gateway dist/engine> --in <jsonl> --out <jsonl> [--mode leakage|nfkc]');
}

const gate = require(path.resolve(dist, 'privacyGate.js'));
const lines = fs.readFileSync(input, 'utf8').split('\n').filter((line) => line !== '');
const answers = lines.map((line) => {
  const record = JSON.parse(line);
  if (mode === 'nfkc') return JSON.stringify(record.normalize('NFKC'));
  const verdict = gate.leakageTest(record);
  return JSON.stringify([verdict.pass, verdict.reasons]);
});
fs.writeFileSync(output, answers.join('\n') + '\n');
