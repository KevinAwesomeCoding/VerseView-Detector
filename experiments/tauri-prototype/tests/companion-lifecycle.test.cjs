'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const path = require('node:path');

test('real Python QA companion validates readiness and shuts down cleanly in its temp profile', t => {
  const python = process.env.VV_PHASE11_PYTHON || 'python';
  const result = spawnSync(python, [path.join(__dirname, 'companion_lifecycle.py')], {
    encoding: 'utf8', timeout: 55000, windowsHide: true,
    env: { ...process.env, VV_PHASE11_ENABLE_QA_COMPANION: '1' }
  });
  if (result.error?.code === 'ENOENT') return t.skip(`Python executable not found: ${python}`);
  assert.equal(result.error, undefined, result.error?.message);
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.match(result.stdout, /dual-stream settings, guarded Start\/Stop, session rollover and graceful shutdown passed/);
});
