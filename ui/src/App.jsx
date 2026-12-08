import React, { useEffect, useState } from 'react';

const nice = (id) => id.replaceAll('_', ' ');

function useStatus() {
  const [status, setStatus] = useState(null);
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    let timer;
    let stopped = false;
    async function poll() {
      try {
        const response = await fetch('/api/status');
        if (!response.ok) throw new Error(response.statusText);
        const data = await response.json();
        if (!stopped) { setStatus(data); setOffline(false); }
      } catch {
        if (!stopped) setOffline(true);
      }
      if (!stopped) timer = setTimeout(poll, 500);
    }
    poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, []);
  return { status, offline };
}

const post = (path, body) =>
  fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

function Pill({ kind, children }) {
  return <span className={`pill ${kind}`}>{children}</span>;
}

function Banner({ s }) {
  const a = s.auto;
  let kind = 'warn';
  let head = 'Waiting for board';
  let sub = s.steps[0]?.instruction;
  if (s.camera !== 'ok') {
    [kind, head, sub] = ['bad', 'No camera picture', 'Reconnect the phone (Iriun).'];
  } else if (a.phase === 'done' && a.last_run) {
    const r = a.last_run;
    kind = r.verdict === 'PASS' ? 'ok' : r.verdict === 'FAIL' ? 'bad' : 'warn';
    head = `BOARD ${r.verdict}`;
    sub = `${r.passed} of ${r.total} stages passed. Remove or power off the board for the next one.`;
  } else if (a.phase === 'testing') {
    const next = s.steps.find((x) => x.id === a.next);
    head = a.chase_seconds > 0
      ? `Water flow: ${Math.min(a.chase_seconds, a.flow_window).toFixed(0)} / ${a.flow_window.toFixed(0)} s`
      : a.current ? `Seeing: ${nice(a.current)}` : 'Watching...';
    sub = next ? `Next: ${next.instruction}` : '';
  } else if (s.board === 'shifted') {
    [kind, head, sub] = ['bad', 'Board not in position', 'Seat the board, or re-fit if the phone moved.'];
  }
  return (
    <div className={`banner ${kind}`}>
      <div className="headline">{head}</div>
      <div>{sub}</div>
    </div>
  );
}

function Stages({ s }) {
  const a = s.auto;
  const results = a.phase === 'done' && a.last_run ? a.last_run.steps : a.results;
  return (
    <ul className="stages">
      {s.steps.map((step) => {
        const r = results[step.id];
        const next = a.next === step.id;
        return (
          <li key={step.id} className={next ? 'next' : ''}>
            <div className="stage-name">
              <span>{nice(step.id)}</span>
              {r ? <Pill kind={r.ok ? 'ok' : 'bad'}>{r.ok ? 'PASS' : 'FAIL'}</Pill>
                 : next ? <Pill kind="warn">next</Pill> : <Pill kind="">-</Pill>}
            </div>
            {r?.ok && r.note && <div className="note">{r.note}</div>}
            {r && !r.ok && (
              <div className="problem">
                {r.problems.join('; ')}{' '}
                {r.image && <a href={`/evidence/${encodeURIComponent(r.image)}`} target="_blank" rel="noreferrer">picture</a>}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function Level({ label, value }) {
  return (
    <div className="tile">
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value ?? '-'}{value == null ? '' : '%'}</div>
      <div className="bar"><div style={{ width: `${value ?? 0}%` }} /></div>
    </div>
  );
}

function Flag({ label, value, on = 'ON', off = 'OFF' }) {
  return (
    <div className="tile">
      <div className="tile-label">{label}</div>
      <div className={`tile-value ${value ? 'active' : ''}`}>{value == null ? '-' : value ? on : off}</div>
    </div>
  );
}

function Pcb({ pcb }) {
  const [note, setNote] = useState('');
  async function startTest() {
    const response = await post('/api/station/test');
    setNote(response.ok ? 'Sent. If no "# test start" appears in Raw lines, over USB the PCB TX wire must be on GPIO18.' : (await response.json()).error);
  }
  if (!pcb) {
    return (
      <section className="card">
        <h2>PCB data</h2>
        <p className="muted">Not connected. Start the app with <code>--pcb fake</code> or <code>--pcb COM7</code>.</p>
      </section>
    );
  }
  const d = pcb.stat;
  return (
    <section className="card">
      <div className="card-head">
        <h2>PCB data</h2>
        <Pill kind={pcb.state === 'ok' ? 'ok' : pcb.state === 'stale' ? 'bad' : 'warn'}>
          {pcb.state === 'ok' ? 'receiving' : pcb.state === 'stale' ? 'no data' : 'waiting'}
        </Pill>
      </div>
      {pcb.simulated && <div className="notice">SIMULATED DATA. It follows the camera and proves nothing about the board.</div>}
      {pcb.error && <div className="problem">{pcb.error}</div>}
      {!pcb.simulated && (
        <p>
          <button type="button" onClick={startTest} disabled={pcb.state !== 'ok'}>Start / stop sensor test</button>
          <span className="muted"> {note}</span>
        </p>
      )}
      {pcb.station && (
        <p className="muted">
          Station Wi-Fi: {pcb.station.ip ? `connected, ${pcb.station.ip}` : 'not connected'}
          {pcb.station.ap && <><br />Own access point: {pcb.station.ap}, setup page http://{pcb.station.ap_ip}/</>}
        </p>
      )}
      <div className="tiles">
        <Level label="Sump" value={d?.sump} />
        <Level label="Overhead tank" value={d?.tank} />
        <Flag label="Motor" value={d?.motor} />
        <Flag label="Water flow" value={d?.flow} on="YES" off="NO" />
        <Flag label="Switch" value={d?.sw} on="PRESSED" off="OPEN" />
        <div className="tile">
          <div className="tile-label">Faults</div>
          <div className="tile-value">{d ? (d.fault ? `0x${d.fault.toString(16)}` : 'none') : '-'}</div>
        </div>
      </div>
      <p className="muted">
        State: {pcb.text?.state ?? '-'}
        <br />Wet sensors: {pcb.text ? pcb.text.sensors.join(', ') || 'none' : '-'}
        <br />Relay outputs: {pcb.text ? pcb.text.relays.join(', ') || 'none' : '-'}
        <br />LED signals on: {pcb.text ? pcb.text.signals.join(', ') || 'none' : '-'}
        {pcb.text?.faults.length > 0 && <><br />Fault detail: {pcb.text.faults.join(', ')}</>}
      </p>
      <p className="muted">
        Board ID: {pcb.id?.uid ?? '-'} {pcb.id ? `(${pcb.id.variant}, firmware ${pcb.id.fw})` : ''}
        <br />Source: {pcb.source}{pcb.age_s != null ? `, last line ${pcb.age_s}s ago` : ''}, rejected lines: {pcb.bad_lines}
      </p>
      {pcb.mismatches.length > 0 && (
        <div className="alert">
          <strong>PCB and camera disagree</strong>
          <ul>{pcb.mismatches.map((m) => <li key={m.led + m.problem}>{m.led}: {m.problem}</li>)}</ul>
        </div>
      )}
      <details><summary>Raw lines</summary><pre>{pcb.recent.join('\n') || 'none'}</pre></details>
    </section>
  );
}

function Leds({ leds, pcb }) {
  const driven = new Set(pcb?.driven ?? []);
  const live = pcb?.state === 'ok';
  return (
    <section className="card">
      <h2>LEDs</h2>
      <table>
        <thead><tr><th>LED</th><th>Camera</th><th>PCB drives</th><th>Role</th></tr></thead>
        <tbody>
          {[...leds].sort((a, b) => Number(a.name.slice(3)) - Number(b.name.slice(3))).map((led) => (
            <tr key={led.name}>
              <td><span className={`dot ${led.state}`} />{led.name}</td>
              <td>{led.state}</td>
              <td>{live && pcb.mapped.includes(led.name) ? (driven.has(led.name) ? 'on' : 'off') : '-'}</td>
              <td className="muted">{led.role}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function BoardId({ s }) {
  const [text, setText] = useState('');
  const [note, setNote] = useState('');
  async function save(event) {
    event.preventDefault();
    if (!text.trim()) return;
    const reply = await (await post('/api/serial', { serial: text })).json();
    setNote(reply.attached_run_id ? `${reply.board_uid} added to the finished run.` : `${reply.board_uid} set for this board.`);
    setText('');
  }
  async function reset() {
    await post('/api/reset');
    setText('');
    setNote('');
  }
  const current = s.auto.serial || s.auto.last_run?.serial;
  return (
    <>
      <form className="row" onSubmit={save}>
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={40} placeholder="Type or scan board ID" />
        <button type="submit">Set ID</button>
        <button type="button" className="secondary" onClick={reset}>Reset / new board</button>
      </form>
      <div className="muted">Current ID: {current || 'none'} {note && ` - ${note}`}</div>
    </>
  );
}

export default function App() {
  const { status: s, offline } = useStatus();
  if (!s) return <div className="loading">{offline ? 'The laptop app is not running.' : 'Loading...'}</div>;
  return (
    <>
      <header>
        <h1>FCT Station <span className="muted">{s.variant}</span></h1>
        <nav>
          <Pill kind={offline ? 'bad' : s.camera === 'ok' ? 'ok' : 'bad'}>
            {offline ? 'app not reachable' : `camera ${s.camera}`}
          </Pill>
          <Pill kind={s.board === 'ok' ? 'ok' : s.board === 'shifted' ? 'bad' : 'warn'}>board {s.board}</Pill>
          <a href="/history">History</a>
        </nav>
      </header>
      {s.db_error && <div className="alert top">{s.db_error}</div>}
      <main>
        <div className="column">
          <section className="card"><h2>Camera</h2><img src="/stream.mjpg" alt="Live camera view with LED boxes" /></section>
          <Leds leds={s.leds} pcb={s.pcb} />
        </div>
        <div className="column">
          <section className="card"><Banner s={s} /><BoardId s={s} /><Stages s={s} /></section>
          <Pcb pcb={s.pcb} />
        </div>
      </main>
    </>
  );
}
