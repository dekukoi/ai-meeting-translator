const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {setImmediate: tick} = require('node:timers/promises');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../public/app.js'), 'utf8');
const viewport = {left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600};

class Element extends EventTarget {
  constructor(tagName, value = '') {
    super();
    this.tagName = tagName;
    this.value = value;
    this.children = [];
    this.dataset = {};
    this.scrollHeight = this.clientHeight = this.scrollTop = 0;
  }

  setAttribute(key, value) { this[key] = value; }
  contains(node) { return this === node || this.children.some((child) => child.contains(node)); }
  focus() { this.focused = true; }
  get options() { return this.children; }
  get firstChild() { return this; }
  get textContent() { return this.text ?? this.children.map((child) => child.textContent).join(''); }
  set textContent(value) { this.text = value; this.children = []; }
  getBoundingClientRect() { return viewport; }
  append(...children) {
    for (const child of children) child.parent = this;
    this.children.push(...children);
  }

  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
  }

  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
  querySelector(tag) { return this.querySelectorAll(tag)[0]; }
  querySelectorAll(tag) { return this.children.filter((child) => child.tagName === tag); }
}

const options = {allowed: ['it', 'vi'], panes: ['it', 'en', 'vi'], shared: 'en', lock: null, mode: 'live'};

function snapshot(revision, state = 'listening', details = {}) {
  return {
    revision, state, run: state === 'idle' ? null : 'demo-run', source: 'demo', options,
    detail: '', paragraphs: [], draft: null, export: null, ...details,
  };
}

function browser(devicePreferences = new Map()) {
  const nodes = Object.fromEntries([
    'source', 'lock', 'mode', 'device', 'action', 'status',
    'message', 'error', 'source-note', 'refresh-sources', 'export', 'board', 'empty-board', 'empty-hint',
    'model-setup', 'model-issue', 'use-demo',
    'audio-device', 'audio-device-field', 'audio-device-label', 'audio-device-note', 'active-source',
    'meeting-setup', 'caption-settings', 'open-setup', 'open-caption-settings', 'stop', 'timing-note',
    'logging-note', 'other-language', 'shared-language', 'my-language', 'languages-note', 'lock-note',
  ].map((id) => [id, new Element(id)]));
  nodes.status.append(new Element('span'));
  nodes['logging-note'].textContent = 'Caption text is logged locally for evaluation.';

  const document = new EventTarget();
  let captionRect = viewport;
  const ranges = [];
  document.visibilityState = 'visible';
  document.getElementById = (id) => nodes[id];
  document.createElement = (tag) => new Element(tag);
  document.createRange = () => {
    const range = {};
    return {
      setStart(node, offset) { range.text = node.textContent; range.start = offset; },
      setEnd(node, offset) { range.end = offset; },
      getClientRects() { ranges.push(range); return [captionRect]; },
    };
  };
  const window = new EventTarget();
  window.innerWidth = 800;
  window.innerHeight = 600;
  const calls = [];
  const responses = [];
  const frames = [];
  let stream;
  vm.runInNewContext(script, {
    document,
    window,
    localStorage: {
      getItem: (key) => devicePreferences.get(key) ?? null,
      setItem: (key, value) => devicePreferences.set(key, value),
    },
    crypto: {randomUUID: () => 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b'},
    requestAnimationFrame: (handler) => frames.push(handler),
    EventSource: class {
      constructor(url) {
        assert.equal(url, '/api/events');
        stream = this;
      }
    },
    fetch: (url, init) => {
      calls.push({url, body: init && JSON.parse(init.body)});
      return new Promise((resolve, reject) => responses.push({
        respond(data, status) {
          resolve({ok: status >= 200 && status < 300, status, json: async () => data});
        },
        reject,
      }));
    },
  });

  return {
    nodes, calls, stream, ranges,
    frame() { for (const callback of frames.splice(0)) callback(); },
    visibility(visibility) {
      document.visibilityState = visibility;
      document.dispatchEvent(new Event('visibilitychange'));
    },
    captionInView(inView) {
      captionRect = inView ? viewport : {...viewport, top: 800, bottom: 1400};
      window.dispatchEvent(new Event('scroll'));
    },
    async respond(body, status = 200) {
      assert.ok(responses.length, 'responds to a pending request');
      responses.shift().respond(body, status);
      await tick();
    },
    async reject() {
      assert.ok(responses.length, 'rejects a pending request');
      responses.shift().reject(new TypeError('Network request failed'));
      await tick();
    },
    publish(state) { stream.onmessage({data: JSON.stringify(state)}); },
    change(node, value) {
      assert.equal(node.disabled, false);
      if (typeof value === 'boolean') node.checked = value;
      else node.value = value;
      node.dispatchEvent(new Event('change'));
    },
    shortcut(digit) {
      const event = new Event('keydown', {cancelable: true});
      Object.assign(event, {altKey: true, key: digit, code: `Digit${digit}`});
      return !document.dispatchEvent(event);
    },
    click(node) {
      assert.equal(node.disabled, false);
      node.dispatchEvent(new Event('click'));
    },
    pane(role) { return nodes.board.children.find((child) => child.dataset.role === role); },
    captions(langOrRole) {
      const pane = this.pane(langOrRole) ?? nodes.board.children.find((child) => child.dataset.lang === langOrRole);
      return pane.children[1].children.slice(1).map((row) => row.children.map((part) => part.textContent));
    },
  };
}

const demoAndRecording = [
  {id: 'demo', label: 'Guided demo · scripted captions'},
  {id: 'clip:en', label: 'Accented English sample'},
];
const sources = {
  sources: [
    ...demoAndRecording,
    {id: 'pulse:mic', label: 'Microphone / input · Local microphone'},
  ],
};

function startStream(client, state) {
  client.stream.onopen();
  client.publish(state);
}

test('offers combined capture when available and starts it as one meeting source', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const combined = {id: 'desktop-and-mic', label: 'Desktop Audio + Microphone'};
  await client.respond({...sources, sources: [...sources.sources, combined]});
  startStream(client, snapshot(0, 'idle'));
  assert.equal(nodes.source.options.find(({value}) => value === combined.id).textContent, combined.label);
  client.change(nodes.source, combined.id);
  assert.equal(nodes['audio-device-field'].hidden, true);
  assert.match(nodes['source-note'].textContent, /system default output and microphone/);
  client.click(nodes.action);
  assert.equal(calls.at(-1).body.source, combined.id);
  await client.respond(snapshot(1, 'listening', {source: combined.id, capture_source: combined.id}));
  assert.equal(nodes['active-source'].textContent, combined.label);
});

test('renders and observes both combined-input drafts in their speaker panes', async () => {
  const client = browser();
  const source = 'desktop-and-mic';
  await client.respond({...sources, sources: [...sources.sources, {id: source, label: 'Desktop Audio + Microphone'}]});
  startStream(client, snapshot(3, 'listening', {
    source,
    options: {...options, allowed: ['it', 'en'], panes: ['it', 'en']},
    drafts: [
      {input: 'mic', lang: 'en', start: 0, texts: {en: 'My words', it: 'Le mie parole'}},
      {input: 'desktop', lang: 'it', start: 0.1, texts: {it: 'Buongiorno', en: 'Good morning'}},
    ],
    english_publications: [
      {input: 'mic', final: false, revision: 2, offset: 0, length: 8},
      {input: 'desktop', final: false, revision: 3, offset: 0, length: 12},
    ],
  }));
  assert.deepEqual(client.captions('other'), [
    ['Translated from English · You', '', 'Le mie parole'],
    ['Spoken in Italian · Other speaker', '', 'Buongiorno'],
  ]);
  assert.deepEqual(client.captions('shared'), [
    ['Spoken in English · You', '', 'My words'],
    ['Translated from Italian · Other speaker', '', 'Good morning'],
  ]);
  assert.deepEqual(client.captions('mine'), [['Spoken in English · You', '', 'My words']]);
  client.frame();
  client.frame();
  assert.deepEqual(client.calls.filter(({url}) => url === '/api/caption-observation')
    .map(({body}) => body.revision).sort(), [2, 3]);
});

test('starts desktop audio on the system output by default and shows the current route', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const headset = {id: 'pulse:headset.monitor', label: 'Speaker monitor · Monitor of Headset'};
  const automatic = {id: 'pulse:@DEFAULT_MONITOR@', label: 'Automatic (system default)'};
  await client.respond({...sources, sources: [...sources.sources, headset, automatic], default_output: headset.id});
  startStream(client, snapshot(0, 'idle'));
  assert.equal(nodes.source.value, 'desktop');
  assert.equal(nodes['audio-device-label'].textContent, 'Output device');
  assert.equal(nodes['audio-device'].value, 'pulse:@DEFAULT_MONITOR@');
  assert.match(nodes['audio-device-note'].textContent, /Following system output.*Headset/);
  assert.equal(nodes['audio-device'].options.find(({value}) => value === headset.id).textContent, 'Headset');
  assert.match(nodes['logging-note'].textContent, /logged locally/);
  client.click(nodes.action);
  assert.equal(calls.at(-1).body.source, 'pulse:@DEFAULT_MONITOR@');
  assert.equal(calls.at(-1).body.debug, true);
  await client.respond(snapshot(1, 'listening', {source: 'pulse:@DEFAULT_MONITOR@', capture_source: headset.id}));
  assert.match(nodes['active-source'].textContent, /Desktop Audio.*Headset.*Automatic/);
});

test('reports the captured output when the automatic route changes', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const automatic = {id: 'pulse:@DEFAULT_MONITOR@', label: 'Automatic (system default)'};
  const headset = {id: 'pulse:headset.monitor', label: 'Speaker monitor · Headset'};
  const speakers = {id: 'pulse:speakers.monitor', label: 'Speaker monitor · Speakers'};
  const display = {id: 'pulse:display.monitor', label: 'Speaker monitor · Display'};
  const initial = {...sources, sources: [...sources.sources, headset, automatic], default_output: headset.id};
  await client.respond(initial);
  startStream(client, snapshot(1, 'loading', {source: automatic.id}));
  assert.match(nodes['active-source'].textContent, /Desktop Audio.*Automatic/);
  assert.doesNotMatch(nodes['active-source'].textContent, /Headset/);
  client.publish(snapshot(2, 'listening', {source: automatic.id, capture_source: headset.id}));
  assert.match(nodes['active-source'].textContent, /Headset/);
  client.publish(snapshot(3, 'listening', {source: automatic.id, capture_source: speakers.id}));
  assert.equal(calls.at(-1).url, '/api/sources');
  assert.doesNotMatch(nodes['active-source'].textContent, /Headset/);
  client.publish(snapshot(4, 'listening', {source: automatic.id, capture_source: display.id}));
  await client.respond({...initial, sources: [...initial.sources, speakers], default_output: speakers.id});
  assert.doesNotMatch(nodes['active-source'].textContent, /Speakers/);
  await client.respond({...initial, sources: [...initial.sources, display], default_output: display.id});
  assert.match(nodes['active-source'].textContent, /Desktop Audio.*Display.*Automatic/);
});

test('remembers manually selected input and output devices independently', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const headset = {id: 'pulse:headset.monitor', label: 'Speaker monitor · Headset'};
  const deskMic = {id: 'pulse:desk-mic', label: 'Microphone / input · Desk microphone'};
  await client.respond({
    sources: [...sources.sources, headset, deskMic,
      {id: 'pulse:@DEFAULT_MONITOR@', label: 'Automatic (system default)'},
      {id: 'pulse:@DEFAULT_SOURCE@', label: 'Automatic (system default)'}],
    default_input: 'pulse:mic',
    default_output: headset.id,
  });
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes['audio-device'], headset.id);
  client.change(nodes.source, 'mic');
  assert.equal(nodes['audio-device'].value, 'pulse:@DEFAULT_SOURCE@');
  assert.match(nodes['audio-device-note'].textContent, /Following system input.*Local microphone/);
  client.change(nodes['audio-device'], deskMic.id);
  client.change(nodes.source, 'desktop');
  assert.equal(nodes['audio-device'].value, headset.id);
  client.change(nodes.source, 'mic');
  assert.equal(nodes['audio-device'].value, deskMic.id);
  client.click(nodes.action);
  assert.equal(calls.at(-1).body.source, deskMic.id);
  await client.respond(snapshot(1, 'listening', {source: deskMic.id, capture_source: deskMic.id}));
  assert.match(nodes['active-source'].textContent, /Microphone.*Desk microphone.*Pinned/);
});

test('opens either settings panel and enters and leaves compact reading with keyboard focus', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const setup = nodes['meeting-setup'];
  const captions = nodes['caption-settings'];
  const setupButton = nodes['open-setup'];
  const captionsButton = nodes['open-caption-settings'];
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  assert.equal(setupButton['aria-expanded'], 'true');
  assert.equal(setup.hidden, false);
  assert.equal(captionsButton['aria-expanded'], 'false');
  assert.equal(captions.hidden, true);
  client.click(captionsButton);
  assert.equal(setupButton['aria-expanded'], 'false');
  assert.equal(setup.hidden, true);
  assert.equal(captionsButton['aria-expanded'], 'true');
  assert.equal(captions.hidden, false);
  client.click(setupButton);
  await client.respond(sources);
  client.click(nodes.action);
  await client.respond(snapshot(1));
  assert.equal(setup.hidden, true);
  assert.equal(setupButton.disabled, true);
  assert.equal(nodes.stop.hidden, false);
  assert.equal(nodes.stop.textContent, 'Stop demo');
  assert.equal(nodes.stop.focused, true);
  client.click(captionsButton);
  client.change(nodes.mode, 'hybrid');
  assert.match(nodes['timing-note'].textContent, /speech chunk ends/);
  assert.deepEqual(calls.at(-1), {url: '/api/config', body: {...options, run: 'demo-run', mode: 'hybrid'}});
  await client.respond(snapshot(2, 'listening', {options: {...options, mode: 'hybrid'}}));
  client.click(nodes.stop);
  assert.deepEqual(calls.at(-1), {url: '/api/stop', body: {run: 'demo-run'}});
  await client.respond(snapshot(3, 'stopping'));
  assert.equal(nodes.stop.disabled, true);
  assert.equal(setup.hidden, true);
  client.publish(snapshot(4, 'finished', {export: 'meetings/demo-run/transcript.md'}));
  assert.equal(setup.hidden, false);
  assert.equal(captions.hidden, true);
  assert.equal(nodes.stop.hidden, true);
  assert.equal(nodes.action.focused, true);
  assert.equal(nodes.export.hidden, false);
});

test('restores setup and the demo fallback when a startup error arrives before the Start response', async () => {
  const client = browser();
  const {nodes} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'clip:en');
  client.click(nodes.action);
  client.click(nodes['open-caption-settings']);
  client.publish(snapshot(2, 'error', {source: 'clip:en', detail: 'Could not initialize recognition on CUDA.'}));
  await client.respond(snapshot(1, 'loading', {source: 'clip:en'}));
  assert.equal(nodes['meeting-setup'].hidden, false);
  assert.equal(nodes['caption-settings'].hidden, true);
  assert.equal(nodes['model-setup'].hidden, false);
  assert.match(nodes.error.textContent, /Could not initialize recognition on CUDA/);
  assert.equal(nodes.action.focused, true);
  client.click(nodes['use-demo']);
  assert.equal(nodes.action.textContent, 'Start demo');
});

test('displays the same shared language in each tab and keeps speaker captions in their original language', async () => {
  const organizer = browser();
  await organizer.respond(sources);
  startStream(organizer, snapshot(0, 'idle'));
  organizer.change(organizer.nodes['shared-language'], 'it');
  organizer.click(organizer.nodes.action);
  const selected = {...options, shared: 'it', panes: ['it', 'vi']};
  assert.deepEqual(organizer.calls.at(-1).body, {
    ...selected, source: 'demo', device: organizer.nodes.device.value, debug: true,
  });
  const italian = {lang: 'it', texts: {it: 'Giovedì.'}};
  const vietnamese = {lang: 'vi', texts: {it: 'Va bene.', vi: 'Được.'}};
  const active = snapshot(2, 'listening', {options: selected, paragraphs: [italian], draft: vietnamese});
  organizer.publish(active);
  await organizer.respond(snapshot(1, 'loading', {options: selected}));
  const independent = browser();
  await independent.respond(sources);
  startStream(independent, active);
  for (const reader of [organizer, independent]) {
    assert.equal(reader.pane('shared').dataset.lang, 'it');
    assert.deepEqual(reader.captions('shared'), [
      ['Spoken in Italian · Other speaker', 'Giovedì.', ''],
      ['Translated from Vietnamese · You', '', 'Va bene.'],
    ]);
    assert.deepEqual(reader.captions('other'), [['Spoken in Italian · Other speaker', 'Giovedì.', '']]);
    assert.deepEqual(reader.captions('mine'), [['Spoken in Vietnamese · You', '', 'Được.']]);
  }
});

test('restores the selected shared language from the reconnect snapshot when the Start response is lost', async () => {
  const client = browser();
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(client.nodes['shared-language'], 'vi');
  client.click(client.nodes.action);
  client.stream.onerror();
  await client.reject();
  const active = snapshot(2, 'listening', {options: {...options, shared: 'vi', panes: ['it', 'vi']}});
  startStream(client, active);
  await client.respond(sources);
  assert.equal(client.pane('shared').dataset.lang, 'vi');

  const reloaded = browser();
  await reloaded.respond(sources);
  startStream(reloaded, active);
  assert.equal(reloaded.pane('shared').dataset.lang, 'vi');
});

test('does not restore an unconfirmed selection after a different meeting supersedes it', async () => {
  const client = browser();
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(client.nodes['shared-language'], 'vi');
  client.click(client.nodes.action);
  await client.reject();
  client.publish(snapshot(2, 'listening', {source: 'clip:en', run: 'other-run'}));
  assert.equal(client.pane('shared').dataset.lang, 'en');
  client.publish(snapshot(3, 'listening', {run: 'later-run'}));
  assert.equal(client.pane('shared').dataset.lang, 'en');
});

test('does not apply a late Start response’s shared language to a different run', async () => {
  const client = browser();
  const {nodes} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes['shared-language'], 'it');
  client.click(nodes.action);
  client.publish(snapshot(4, 'listening', {run: 'another-run'}));
  await client.respond(snapshot(1, 'loading', {options: {...options, shared: 'it'}}));
  assert.equal(client.pane('shared').dataset.lang, 'en');
});

test('uses the active meeting’s shared language when another tab won Start', async () => {
  const client = browser();
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(client.nodes['shared-language'], 'vi');
  client.click(client.nodes.action);
  const active = snapshot(1, 'listening', {run: 'another-tab'});
  client.publish(active);
  assert.equal(client.pane('shared').dataset.lang, 'en');
  await client.respond({error: 'A meeting is already active'}, 400);
  assert.equal(client.pane('shared').dataset.lang, 'en');

  const reloaded = browser();
  await reloaded.respond(sources);
  startStream(reloaded, active);
  assert.equal(reloaded.pane('shared').dataset.lang, 'en');
});

test('sends spoken roles in shortcut order and keeps shared language independent', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  assert.equal(nodes['other-language'].value, 'it');
  assert.equal(nodes['shared-language'].value, 'en');
  assert.equal(nodes['my-language'].value, 'vi');
  client.change(nodes['other-language'], 'vi');
  assert.equal(nodes['my-language'].value, 'it');
  client.change(nodes['shared-language'], 'it');
  assert.deepEqual(nodes.lock.options.map(({value}) => value), ['', 'vi', 'it']);
  assert.equal(client.shortcut('1'), true);
  client.change(nodes['other-language'], '');
  assert.deepEqual(nodes.lock.options.map(({value}) => value), ['', 'it']);
  assert.equal(nodes.lock.value, '');
  const panes = nodes.board.children;
  assert.deepEqual(panes.map((pane) => pane.dataset.role), ['shared', 'other', 'mine']);
  assert.equal(panes[1].hidden, true);
  assert.equal(panes[0].dataset.lang, 'it');
  assert.equal(panes[2].dataset.lang, 'it');
  client.click(nodes.action);
  assert.deepEqual(calls.at(-1).body, {
    source: 'demo', device: nodes.device.value, debug: true,
    allowed: ['it'], panes: ['it'], shared: 'it', lock: null, mode: 'live',
  });
});

test('keeps translations in the shared pane when the caption stream reconnects', async () => {
  const client = browser();
  await client.respond(sources);
  const italian = {lang: 'it', texts: {it: 'Giovedì.', en: 'Thursday.'}};
  const vietnamese = {lang: 'vi', texts: {en: 'Okay.', vi: 'Được.'}};
  startStream(client, snapshot(1, 'listening', {paragraphs: [italian], draft: vietnamese}));
  assert.equal(client.pane('shared').children[1].children[2].dataset.author, 'mine');
  const final = snapshot(2, 'listening', {paragraphs: [italian, vietnamese]});
  client.stream.onerror();
  startStream(client, final);
  await client.respond(sources);
  assert.deepEqual(client.captions('shared'), [
    ['Translated from Italian · Other speaker', 'Thursday.', ''],
    ['Translated from Vietnamese · You', 'Okay.', ''],
  ]);
  assert.deepEqual(client.captions('other'), [['Spoken in Italian · Other speaker', 'Giovedì.', '']]);
  assert.deepEqual(client.captions('mine'), [['Spoken in Vietnamese · You', 'Được.', '']]);
});

test('starts using local setup after idle updates and stops with a downloadable transcript', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  assert.match(nodes['source-note'].textContent, /scripted captions/);
  assert.deepEqual(nodes.board.children.map((pane) => pane.dataset.lang), ['en', 'it', 'vi']);
  client.change(nodes['my-language'], 'en');
  client.change(nodes.source, 'clip:en');
  assert.match(nodes['source-note'].textContent, /local speech recognition/);
  assert.equal(client.shortcut('2'), true);
  client.change(nodes.mode, 'hybrid');
  client.change(nodes.device, 'cpu');

  client.publish(snapshot(1, 'idle'));
  assert.equal(nodes.lock.value, 'en');
  assert.deepEqual(nodes.board.children.filter((pane) => !pane.hidden).map((pane) => pane.dataset.lang), ['en', 'it', 'en']);
  client.click(nodes.action);
  const chosen = {
    allowed: ['it', 'en'], panes: ['it', 'en'], shared: 'en', lock: 'en', mode: 'hybrid',
  };
  assert.deepEqual(calls.at(-1), {
    url: '/api/start', body: {...chosen, source: 'clip:en', device: 'cpu', debug: true},
  });
  const active = {options: chosen, source: 'clip:en'};
  await client.respond(snapshot(2, 'loading', active));
  assert.equal(nodes.source.disabled, true);
  assert.equal(nodes.stop.textContent, 'Stop meeting');
  client.click(nodes.stop);
  assert.deepEqual(calls.at(-1), {url: '/api/stop', body: {run: 'demo-run'}});
  await client.respond(snapshot(3, 'stopping', active));
  assert.equal(nodes.stop.disabled, true);
  client.publish(snapshot(4, 'finished', {...active, detail: 'Transcript saved', export: 'meetings/demo-run/transcript.md'}));
  assert.equal(nodes.export.hidden, false);
  assert.equal(nodes.export.download, 'demo-run-transcript.md');
  assert.equal(nodes.action.textContent, 'Start meeting');
});

test('uses the active meeting options and resumes after a request error and a disconnected stream', async () => {
  const client = browser();
  const {nodes, calls, stream} = client;
  await client.respond({error: 'Unavailable'}, 503);
  const chosen = {allowed: ['vi', 'it'], panes: ['en', 'vi'], lock: 'vi', mode: 'hybrid'};
  const active = {options: chosen, source: 'pulse:mic'};
  startStream(client, snapshot(5, 'listening', active));
  assert.equal(nodes.source.value, 'mic');
  assert.equal(nodes['audio-device'].value, 'pulse:mic');
  assert.equal(nodes.mode.value, 'hybrid');
  assert.equal(nodes.lock.value, 'vi');
  assert.equal(nodes['refresh-sources'].hidden, false);
  client.click(nodes['refresh-sources']);
  await client.respond(sources);
  assert.equal(nodes['refresh-sources'].hidden, true);

  assert.equal(client.shortcut('2'), true);
  assert.deepEqual(calls.at(-1), {
    url: '/api/config', body: {...chosen, lock: 'it', run: 'demo-run'},
  });
  await client.respond({error: 'Try the lock again.'}, 400);
  assert.equal(nodes.error.hidden, false);
  assert.equal(nodes.lock.value, 'vi');
  assert.equal(client.shortcut('2'), true);
  await client.respond(snapshot(6, 'listening', {...active, options: {...chosen, lock: 'it'}}));
  assert.equal(nodes.error.hidden, true);
  assert.equal(nodes.lock.value, 'it');

  assert.equal(client.shortcut('0'), true);
  client.publish(snapshot(8, 'listening', {...active, options: {...chosen, lock: null, mode: 'live'}}));
  await client.respond(snapshot(7, 'listening', {...active, options: {...chosen, lock: null}}));
  assert.equal(nodes.mode.value, 'live');
  assert.equal(nodes.lock.value, '');
  stream.onerror();
  assert.match(nodes.status.textContent, /Reconnecting/);
  assert.equal(nodes.stop.disabled, true);
  startStream(client, snapshot(1, 'listening', {...active, run: 'new-run'}));
  await client.respond(sources);
  assert.equal(nodes.status.textContent, 'Listening');
  assert.equal(nodes.stop.disabled, false);
  assert.equal(nodes.lock.value, 'vi');
});

test('can use the demo and a recording with a device warning and start with the recovered speaker monitor', async () => {
  const client = browser();
  const {nodes, calls} = client;
  const warning = 'Audio devices unavailable. Check PulseAudio or PipeWire and pactl.';
  const refresh = nodes['refresh-sources'];
  await client.respond({sources: demoAndRecording, warning});
  startStream(client, snapshot(0, 'idle'));
  assert.match(nodes['source-note'].textContent, /Audio devices unavailable/);
  assert.equal(refresh.hidden, false);
  assert.equal(nodes.source.value, 'demo');
  assert.equal(nodes.action.disabled, false);
  client.change(nodes.source, 'clip:en');
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'clip:en');
  await client.respond(snapshot(1, 'listening', {source: 'clip:en'}));
  client.publish(snapshot(2, 'finished', {source: 'clip:en'}));

  client.click(refresh);
  assert.deepEqual(calls.at(-1), {url: '/api/sources', body: undefined});
  assert.equal(refresh.disabled, true);
  const monitor = {id: 'pulse:headset.monitor', label: 'Speaker monitor · Headset'};
  await client.respond({sources: [...demoAndRecording, monitor], warning: null});
  assert.doesNotMatch(nodes['source-note'].textContent, /Audio devices unavailable/);
  assert.equal(nodes.source.value, 'clip:en');
  assert.ok(nodes.source.options.some((option) => option.value === 'desktop'));
  client.change(nodes.source, 'desktop');
  assert.equal(nodes['audio-device'].value, monitor.id);
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, monitor.id);
});

test('offers the scripted demo and retry when initial discovery fails', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.reject();
  startStream(client, snapshot(0, 'idle'));
  assert.equal(nodes.source.value, 'demo');
  assert.match(nodes['source-note'].textContent, /Could not load audio sources/);
  assert.equal(nodes['refresh-sources'].disabled, false);
  client.click(nodes.action);
  assert.equal(calls.at(-1).body.source, 'demo');
  await client.respond(snapshot(1, 'listening'));
});

test('finds a newly connected microphone after healthy discovery and preserves setup', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond({sources: demoAndRecording, warning: null});
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'clip:en');
  client.change(nodes['my-language'], 'en');
  client.change(nodes.lock, 'en');
  client.change(nodes.mode, 'hybrid');
  client.change(nodes.device, 'cpu');

  assert.equal(nodes['refresh-sources'].hidden, false);
  client.click(nodes['refresh-sources']);
  await client.respond(sources);
  assert.equal(nodes.source.value, 'clip:en');
  assert.ok(nodes.source.options.some((option) => option.value === 'mic'));
  client.change(nodes.source, 'mic');
  client.click(nodes.action);
  assert.deepEqual(calls.at(-1), {
    url: '/api/start',
    body: {source: 'pulse:mic', allowed: ['it', 'en'], panes: ['it', 'en'], shared: 'en', lock: 'en',
      mode: 'hybrid', device: 'cpu', debug: true},
  });
});

test('explains what real audio needs and offers a working guided demo from setup', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond({...sources, model_setup_issue: 'model-files'});
  startStream(client, snapshot(0, 'idle'));
  assert.equal(nodes.action.textContent, 'Start demo');
  assert.equal(nodes.board.hidden, true);
  assert.equal(nodes['empty-board'].hidden, false);

  client.change(nodes.source, 'clip:en');
  assert.equal(nodes.action.disabled, true);
  assert.equal(nodes.status.textContent, 'Model setup required');
  assert.equal(nodes['model-setup'].hidden, false);
  assert.match(nodes['model-issue'].textContent, /Whisper and NLLB/);
  assert.equal(nodes.error.hidden, true);

  client.click(nodes['refresh-sources']);
  await client.respond({...sources, model_setup_issue: 'python-packages'});
  assert.match(nodes['model-issue'].textContent, /Python inference packages/);
  assert.equal(nodes.action.disabled, true);
  client.click(nodes['refresh-sources']);
  await client.respond({...sources, model_setup_issue: null});
  assert.equal(nodes.action.disabled, false);
  assert.equal(nodes['model-setup'].hidden, true);
  assert.equal(nodes.source.value, 'clip:en');

  client.click(nodes['refresh-sources']);
  await client.respond({...sources, model_setup_issue: 'model-files'});
  client.click(nodes['use-demo']);
  assert.equal(nodes['model-setup'].hidden, true);
  assert.equal(nodes.source.value, 'demo');
  assert.equal(nodes.action.focused, true);
  client.click(nodes.action);
  assert.equal(calls.at(-1).body.source, 'demo');
  await client.respond(snapshot(1, 'listening'));
  assert.equal(nodes.status.textContent, 'Playing demo');
  assert.equal(nodes.board.hidden, false);
  assert.equal(nodes['empty-board'].hidden, true);
});

test('uses the available source displayed after the selected microphone disappears during setup', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'mic');
  client.click(nodes['refresh-sources']);
  await client.respond({sources: demoAndRecording, warning: null});
  assert.equal(nodes.source.value, 'demo');
  assert.ok(nodes.source.options.every((option) => option.value !== 'mic'));
  assert.ok(calls.every(({url}) => url === '/api/sources'));
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'demo');
});

test('keeps the active source during an in-flight refresh and falls back after the meeting finishes', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond(sources);
  startStream(client, snapshot(0, 'idle'));
  client.change(nodes.source, 'mic');
  client.click(nodes['refresh-sources']);

  const paragraph = {lang: 'it', start: 0, texts: {it: 'Grazie.', en: 'Thank you.'}};
  const run = {source: 'pulse:mic', paragraphs: [paragraph]};
  client.publish(snapshot(1, 'listening', run));
  await client.respond({sources: demoAndRecording, warning: null});
  assert.equal(nodes.source.value, 'mic');
  assert.equal(nodes['audio-device'].value, 'pulse:mic');
  assert.equal(nodes.source.disabled, true);
  assert.equal(nodes.stop.textContent, 'Stop meeting');

  client.publish(snapshot(2, 'finished', {...run, export: 'meetings/demo-run/transcript.md'}));
  assert.equal(nodes.source.value, 'demo');
  assert.equal(nodes.export.hidden, false);
  assert.deepEqual(client.captions('en'), [['Translated from Italian · Other speaker', 'Thank you.', '']]);
  assert.match(nodes.message.textContent, /displayed captions used local speech recognition/);
  assert.ok(calls.every(({url}) => url === '/api/sources'));
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'demo');
});

test('loads a saved real meeting on a fresh page and keeps its source clear when preparing the next meeting', async () => {
  const client = browser();
  const {nodes} = client;
  await client.respond(sources);
  const saved = snapshot(3, 'finished', {
    source: 'clip:en', options: {...options, panes: ['en']}, export: 'meetings/demo-run/transcript.md',
  });
  startStream(client, saved);
  assert.equal(nodes.source.value, 'clip:en');
  assert.equal(nodes.export.hidden, false);
  assert.match(nodes['source-note'].textContent, /local speech recognition/);
  assert.deepEqual(nodes.board.children.filter((pane) => !pane.hidden).map((pane) => pane.dataset.lang), ['en']);
  client.change(nodes.source, 'demo');
  client.publish(saved);
  assert.equal(nodes.source.value, 'demo');
  assert.match(nodes.message.textContent, /displayed captions used local speech recognition/);
  assert.match(nodes['source-note'].textContent, /scripted demo|scripted captions/);
});

test('restores a finished meeting source against the fresh discovery list on reconnect', async (t) => {
  for (const snapshotFirst of [true, false]) {
    await t.test(snapshotFirst ? 'snapshot arrives first' : 'discovery arrives first', async () => {
      const client = browser();
      const {nodes, calls, stream} = client;
      await client.respond({sources: demoAndRecording, warning: null});
      startStream(client, snapshot(0, 'idle'));
      stream.onerror();
      stream.onopen();
      const saved = snapshot(3, 'finished', {source: 'pulse:mic'});
      if (snapshotFirst) {
        client.publish(saved);
        assert.equal(nodes.action.disabled, true);
        await client.respond(sources);
      } else {
        await client.respond(sources);
        client.publish(saved);
      }
      assert.equal(nodes.source.value, 'mic');
      assert.equal(nodes['audio-device'].value, 'pulse:mic');
      client.click(nodes.action);
      assert.equal(calls.at(-1).url, '/api/start');
      assert.equal(calls.at(-1).body.source, 'pulse:mic');
    });
  }
});

test('rechecks a finished meeting source that the discovery before that run did not list', async () => {
  const client = browser();
  const {nodes, calls} = client;
  await client.respond({sources: demoAndRecording, warning: null});
  startStream(client, snapshot(0, 'idle'));
  client.publish(snapshot(1, 'listening', {source: 'pulse:mic'}));
  client.publish(snapshot(2, 'finished', {source: 'pulse:mic'}));
  client.click(nodes['refresh-sources']);
  await client.respond(sources);
  assert.equal(nodes.source.value, 'mic');
  assert.equal(nodes['audio-device'].value, 'pulse:mic');
  client.click(nodes.action);
  assert.equal(calls.at(-1).url, '/api/start');
  assert.equal(calls.at(-1).body.source, 'pulse:mic');
});

test('revises a whole draft and groups speech after pauses and language switches', async () => {
  const client = browser();
  await client.respond(sources);
  const italianDraft = {lang: 'it', start: 0, texts: {it: 'Venerdì', en: 'Friday'}};
  startStream(client, snapshot(1, 'listening', {draft: italianDraft}));
  assert.deepEqual(client.captions('en'), [['Translated from Italian · Other speaker', '', 'Friday']]);

  const corrected = {lang: 'it', start: 0, texts: {it: 'Giovedì'}};
  client.publish(snapshot(2, 'listening', {draft: corrected}));
  assert.deepEqual(client.captions('it'), [['Spoken in Italian · Other speaker', '', 'Giovedì']]);
  assert.deepEqual(client.captions('en'), []);
  const italian = {...corrected, texts: {it: 'Giovedì.', en: 'Thursday.'}};
  client.publish(snapshot(3, 'listening', {paragraphs: [italian]}));

  const afterPause = {lang: 'it', start: 5, texts: {it: 'Alle nove.', en: 'At nine.'}};
  client.publish(snapshot(4, 'listening', {paragraphs: [italian], draft: afterPause}));
  assert.deepEqual(client.captions('en'), [['Translated from Italian · Other speaker', 'Thursday.', ' At nine.']]);
  const longerItalian = {...italian, texts: {it: 'Giovedì. Alle nove.', en: 'Thursday. At nine.'}};
  const vietnameseDraft = {lang: 'vi', start: 9, texts: {vi: 'Được.', en: 'OK.'}};
  client.publish(snapshot(5, 'listening', {paragraphs: [longerItalian], draft: vietnameseDraft}));
  assert.deepEqual(client.captions('en'), [
    ['Translated from Italian · Other speaker', 'Thursday. At nine.', ''], ['Translated from Vietnamese · You', '', 'OK.'],
  ]);
  const italianAgain = {lang: 'it', start: 11, texts: {it: 'A presto.', en: 'See you.'}};
  client.publish(snapshot(6, 'listening', {paragraphs: [longerItalian, vietnameseDraft], draft: italianAgain}));
  assert.deepEqual(client.captions('en'), [
    ['Translated from Italian · Other speaker', 'Thursday. At nine.', ''],
    ['Translated from Vietnamese · You', 'OK.', ''],
    ['Translated from Italian · Other speaker', '', 'See you.'],
  ]);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);
});

test('observes only English revisions painted on a visible, connected page', async () => {
  const client = browser();
  await client.respond(sources);
  const draft = {lang: 'it', start: 0, texts: {en: 'Friday'}};
  const paragraph = {lang: 'it', start: 0, texts: {en: '🎙 Thursday.'}};
  const draftMarker = {revision: 1, start: 0, end: 1, final: false, paragraph: null, offset: 0, length: 6};
  const finalMarker = {revision: 4, start: 0, end: 2, final: true, paragraph: 0, offset: 2, length: 9};
  const finished = snapshot(6, 'finished', {paragraphs: [paragraph], english_publications: [finalMarker]});

  startStream(client, snapshot(1, 'listening', {draft, english_publications: [draftMarker]}));
  client.frame();
  client.publish(snapshot(2, 'listening', {english_publications: []}));
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.visibility('hidden');
  client.publish(finished);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.stream.onerror();
  client.visibility('visible');
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.captionInView(false);
  startStream(client, finished);
  await client.respond(sources);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);

  client.captionInView(true);
  client.frame();
  assert.deepEqual(captionReceipts(client), []);
  client.frame();
  const receipt = {
    run: 'demo-run', revision: 4, page: 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b',
  };
  assert.deepEqual(captionReceipts(client), [receipt]);
  assert.deepEqual(client.ranges.at(-1), {text: '🎙 Thursday.', start: 3, end: 12});
  await client.respond({accepted: true});
  assert.equal(client.nodes.error.hidden, true);
  assert.equal(client.nodes.action.disabled, false);
  client.publish(finished);
  client.visibility('hidden');
  client.visibility('visible');
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
});

test('observes English translations from the shared pane and spoken English from a speaker pane', async () => {
  const client = browser();
  await client.respond(sources);
  const englishSpeaker = {...options, allowed: ['it', 'en'], panes: ['it', 'en']};
  startStream(client, captionSnapshot(1, {options: englishSpeaker}));
  assert.equal(client.captions('mine').length, 0);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1]);
  await client.respond({accepted: true});

  client.publish(captionSnapshot(2, {
    options: {...englishSpeaker, shared: 'it'},
    paragraphs: [{lang: 'en', start: 0, texts: {en: 'Thursday.', it: 'Giovedì.'}}],
    english_publications: [{revision: 2, paragraph: 0, final: true, offset: 0, length: 9}],
  }));
  assert.deepEqual(client.captions('mine'), [['Spoken in English · You', 'Thursday.', '']]);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
  await client.respond({accepted: true});
});

test('stops observing the previous run when a new meeting starts', async () => {
  const client = browser();
  await client.respond(sources);
  startStream(client, captionSnapshot(1, {state: 'finished'}));
  client.click(client.nodes.action);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), []);
  await client.respond(captionSnapshot(2, {run: 'new-run'}));
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({run, revision}) => [run, revision]), [['new-run', 2]]);
  await client.respond({accepted: true});
});

function captionSnapshot(revision, details) {
  return snapshot(revision, 'listening', {
    paragraphs: [{lang: 'it', start: 0, texts: {en: 'Thursday.'}}],
    english_publications: [{revision, start: 0, end: 1, final: true, paragraph: 0, offset: 0, length: 9}],
    ...details,
  });
}

function captionReceipts(client) {
  return client.calls.filter(({url}) => url === '/api/caption-observation').map(({body}) => body);
}

test('retries failed caption receipts after a later render or reconnect', async () => {
  const client = browser();
  await client.respond(sources);
  const caption = captionSnapshot(1);
  startStream(client, caption);
  client.frame();
  client.frame();
  const receipt = {run: 'demo-run', revision: 1, page: 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b'};
  assert.deepEqual(captionReceipts(client), [receipt]);

  client.publish(caption);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);

  await client.reject();
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
  assert.equal(client.nodes.error.hidden, true);
  assert.equal(client.nodes.stop.disabled, false);
  assert.deepEqual(client.captions('en'), [['Translated from Italian · Other speaker', 'Thursday.', '']]);

  client.visibility('hidden');
  client.publish(caption);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
  client.captionInView(false);
  client.visibility('visible');
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);

  client.captionInView(true);
  client.publish(caption);
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt]);
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt]);
  await client.respond({error: 'Unavailable'}, 503);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt]);
  assert.equal(client.nodes.error.hidden, true);

  client.stream.onerror();
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt]);
  startStream(client, caption);
  await client.respond(sources);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt, receipt]);
  await client.respond({accepted: true});
  client.stream.onerror();
  startStream(client, caption);
  await client.respond(sources);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client), [receipt, receipt, receipt]);
});

test('another caption painting does not drive a loop of failed receipt retries', async () => {
  const client = browser();
  await client.respond(sources);
  const first = captionSnapshot(1);
  startStream(client, first);
  client.frame();
  client.publish(captionSnapshot(2, {
    paragraphs: [{lang: 'it', start: 0, texts: {en: 'Thursday. In April.'}}],
    english_publications: [
      ...first.english_publications,
      {revision: 2, start: 1, end: 2, final: true, paragraph: 0, offset: 10, length: 9},
    ],
  }));
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1]);
  await client.reject();

  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
  await client.respond({error: 'Unavailable'}, 503);
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
});

test('a failed draft receipt is superseded by a later caption', async () => {
  const client = browser();
  await client.respond(sources);
  startStream(client, snapshot(1, 'listening', {
    draft: {lang: 'it', start: 0, texts: {en: 'Friday'}},
    english_publications: [
      {revision: 1, start: 0, end: 1, final: false, paragraph: null, offset: 0, length: 6},
    ],
  }));
  client.frame();
  client.frame();
  await client.reject();

  client.publish(captionSnapshot(2));
  client.frame();
  client.frame();
  assert.deepEqual(captionReceipts(client).map(({revision}) => revision), [1, 2]);
  await client.respond({accepted: true});
});

test('a late receipt response from an earlier run leaves the current run independent', async (t) => {
  for (const status of [200, 503]) {
    await t.test(`earlier run returns HTTP ${status}`, async () => {
      const client = browser();
      await client.respond(sources);
      startStream(client, captionSnapshot(1));
      client.frame();
      client.frame();
      const current = captionSnapshot(1, {run: 'new-run'});
      client.publish(current);
      client.frame();
      client.frame();
      const earlier = {run: 'demo-run', revision: 1, page: 'c023ae10-7fc2-4fc1-9a74-ad62d89b088b'};
      const receipt = {...earlier, run: 'new-run'};
      assert.deepEqual(captionReceipts(client), [earlier, receipt]);

      await client.respond(status === 200 ? {accepted: true} : {error: 'Unavailable'}, status);
      client.publish(current);
      client.frame();
      client.frame();
      assert.deepEqual(captionReceipts(client), [earlier, receipt]);

      await client.reject();
      client.publish(current);
      client.frame();
      client.frame();
      assert.deepEqual(captionReceipts(client), [earlier, receipt, receipt]);
      await client.respond({accepted: true});
    });
  }
});
