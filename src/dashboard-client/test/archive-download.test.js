const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')

// Exercise the actual model method without loading Vue or the dashboard runtime.
const source = fs.readFileSync(path.join(__dirname, '../src/models/Job.js'), 'utf8')
const method = source.match(/    downloadArchive \(filename, view = false\) \{[\s\S]*?(?=\n    listenConsole \()/)[0]

for (const view of [false, 'true']) {
    test(`archive filenames round-trip with view=${view}`, () => {
        let openedUrl
        const api = {
            openAPIUrl: (url) => {
                openedUrl = url
                return Promise.resolve()
            }
        }
        const job = vm.runInNewContext(`({${method}})`, { NewAPIService: api })
        job.project = { id: 'project-id' }
        job.id = 'job-id'

        for (const filename of [
            'archive/vflow_log_2026-12-23T10:00:09+00:00.txt',
            'archive/execution_logs_2026-12-23T10:00:09+00:00.txt',
            'archive/nested/log with spaces & # ? % + =.txt',
            'archive/unicode-\u2603.txt',
            'all_archives.tar.gz'
        ]) {
            job.downloadArchive(filename, view)
            const url = new URL(openedUrl, 'https://infrabox.example.test/api/v1/')
            assert.equal(url.pathname, '/api/v1/projects/project-id/jobs/job-id/archive/download')
            assert.equal(url.searchParams.get('filename'), filename)
            assert.equal(url.searchParams.get('view'), String(view))
            assert.equal([...url.searchParams].length, 2)
            assert.equal(url.hash, '')
        }
    })
}
