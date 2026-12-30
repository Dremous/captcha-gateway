import assert from 'node:assert/strict'
import { versionCount } from '../webui/src/stats.js'

assert.equal(versionCount({ '3': 5 }, 'v3'), 5)
assert.equal(versionCount({ '4': 2 }, 'v4'), 2)
assert.equal(versionCount({ v3: 3, v4: 1 }, 'v3'), 3)
assert.equal(versionCount({ v3: 3 }, 'v4'), 0)
assert.equal(versionCount({ '3': '4' }, '3'), 4)
assert.equal(versionCount({}, 'v3'), 0)
assert.equal(versionCount(null, 'v4'), 0)
console.log('dashboard stats helper: OK')
