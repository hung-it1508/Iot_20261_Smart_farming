const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function loadDashboard() {
    const elements = new Map();
    const context = vm.createContext({
        console, btoa: (s) => Buffer.from(s).toString('base64'),
        window: { addEventListener() {} },
        document: { getElementById(id) {
            if (!elements.has(id)) elements.set(id, { textContent: '', value: '' });
            return elements.get(id);
        } },
        EventSource: class { close() {} },
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../frontend/js/app.js'), 'utf8'), context);
    return { context, elements, run: (s) => vm.runInContext(s, context) };
}

test('late replay is ordered by measurement time and duplicate replaces existing sample', () => {
    const { run } = loadDashboard();
    run(`
        upsertTelemetryPoint({boot_id:1,seq:2,measured_at:'2026-01-01T00:00:10Z'});
        upsertTelemetryPoint({boot_id:1,seq:1,measured_at:'2026-01-01T00:00:05Z'});
        upsertTelemetryPoint({boot_id:1,seq:1,measured_at:'2026-01-01T00:00:05Z',corrected:true});
    `);
    assert.equal(run('JSON.stringify(telemetryHistory.map(r => r.seq))'), '[1,2]');
    assert.equal(run('telemetryHistory[0].corrected'), true);
});

test('old replay cannot evict the newest samples from the 40-point window', () => {
    const { run } = loadDashboard();
    run(`
        for (let seq=1; seq<=40; seq++) upsertTelemetryPoint({boot_id:1,seq,
            measured_at:new Date(1700000000000 + seq*5000).toISOString()});
        upsertTelemetryPoint({boot_id:1,seq:0,measured_at:'2020-01-01T00:00:00Z'});
    `);
    assert.equal(run('telemetryHistory.length'), 40);
    assert.equal(run('telemetryHistory[39].seq'), 40);
    assert.equal(run('telemetryHistory[0].seq'), 1);
});

test('missing reliability data never renders invented passing measurements', () => {
    const { run, elements } = loadDashboard();
    run('renderReliabilityMetrics({})');
    for (const id of ['met-n1-p95', 'met-n2-ratio', 'met-n3-stop']) {
        assert.equal(elements.get(id).textContent, 'Chưa có số liệu');
    }
    run('renderReliabilityMetrics({n1_online_telemetry_p95_ms:0,delivery_ratio_pct:0,n3_stop_command_p95_ms:0})');
    assert.equal(elements.get('met-n1-p95').textContent, '0 ms');
    assert.match(elements.get('met-n2-ratio').textContent, /^0%/);
});

test('SSE ACK updates active command without waiting for a summary', () => {
    const { run, elements } = loadDashboard();
    run(`
        updateAckBox({id:'cmd-current',type:'STOP',status:'PENDING'});
        scheduleSecondaryRefresh = () => {};
        connectRealtimeStream();
        sseSource.onmessage({data:JSON.stringify({event:'ack',ack:{cmd_id:'cmd-other',status:'COMPLETED'}})});
    `);
    assert.equal(elements.get('ack-status-pill').textContent, 'PENDING');
    run(`sseSource.onmessage({data:JSON.stringify({event:'ack',ack:{cmd_id:'cmd-current',status:'COMPLETED',result:'STOPPED'}})})`);
    assert.equal(elements.get('ack-status-pill').textContent, 'COMPLETED');
    assert.equal(elements.get('ack-cmd-result').textContent, 'STOPPED');
    assert.equal(elements.get('ack-cmd-type').textContent, 'STOP');
});

test('invalid AUTO thresholds never reach the configuration API', async () => {
    const { run } = loadDashboard();
    await run(`
        let requests = 0;
        fetch = async () => { requests++; throw Error('unexpected request'); };
        showToast = () => {};
        for (const [id,value] of Object.entries({'cfg-start-th':60,'cfg-stop-th':40,
            'cfg-pulse-ms':5000,'cfg-soak-ms':60000})) document.getElementById(id).value = value;
        saveIrrigationConfig();
    `);
    assert.equal(run('requests'), 0);
});
