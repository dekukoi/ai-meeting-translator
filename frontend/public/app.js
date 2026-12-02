const languages = {
  it: {name: 'Italiano', option: 'Italian'},
  en: {name: 'English', option: 'English'},
  vi: {name: 'Tiếng Việt', option: 'Vietnamese'},
};
const order = Object.keys(languages);
const activeStates = ['loading', 'listening', 'stopping'];
const statusLabels = {
  idle: 'Ready', loading: 'Loading models', listening: 'Listening',
  stopping: 'Stopping', finished: 'Finished', error: 'Meeting error',
};
const demoLabel = 'Guided demo · scripted captions';

const byId = (id) => document.getElementById(id);
const source = byId('source');
const allowed = [...byId('allowed').querySelectorAll('input')];
const sidePanes = [...byId('panes').querySelectorAll('input')];
const lock = byId('lock');
const mode = byId('mode');
const device = byId('device');
const debug = byId('debug');
const action = byId('action');
const status = byId('status');
const statusLabel = status.querySelector('span');
const message = byId('message');
const error = byId('error');
const sourceNote = byId('source-note');
const refreshSources = byId('refresh-sources');
const download = byId('export');
const board = byId('board');

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

const panes = order.map((lang) => {
  const pane = element('section', 'pane');
  pane.dataset.lang = lang;
  pane.lang = lang;
  const heading = element('h2', '', languages[lang].name);
  const feed = element('div', 'feed');
  feed.tabIndex = 0;
  feed.setAttribute('aria-label', languages[lang].option + ' captions');
  const empty = element('p', 'empty');
  feed.append(empty);
  pane.append(heading, feed);
  board.append(pane);
  return {lang, pane, feed, empty, rows: []};
});

let settings = {
  source: 'demo', allowed: ['it', 'vi'], panes: [...order], lock: null, mode: 'live',
};
let editedSetup = false;
let state;
let sources = [];
let sourcesLoaded = false;
let findingSources = false;
let sourceWarning = '';
let sourceError = '';
let requestError = '';
let pending;
let connected = false;
let interrupted = false;
let streamConnection = 0;
let firstSnapshot = true;
let englishNodes;
let pageId;
let observation;
let observationFrame = null;
let paintCandidates = new Set();

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function showText(node, text) {
  setText(node, text);
  node.hidden = !text;
}

function selectOptions(select, items, value) {
  const sameOptions = select.options.length === items.length && items.every((item, index) => {
    const option = select.options[index];
    return option.value === item.id && option.textContent === item.label;
  });
  if (!sameOptions) {
    select.replaceChildren(...items.map(({id, label}) => {
      const option = element('option', '', label);
      option.value = id;
      return option;
    }));
  }
  select.value = value;
}

function captionParagraphs() {
  const paragraphs = [...(state?.paragraphs ?? [])];
  const draft = state?.draft;
  if (draft) {
    const last = paragraphs.at(-1);
    if (last?.lang === draft.lang) {
      paragraphs[paragraphs.length - 1] = {...last, draft: draft.texts};
    } else {
      paragraphs.push({lang: draft.lang, texts: {}, draft: draft.texts});
    }
  }
  return paragraphs;
}

function renderCaptions(visible) {
  const paragraphs = captionParagraphs();
  englishNodes = null;
  for (const {lang, pane, feed, empty, rows} of panes) {
    const show = visible.includes(lang);
    const follow = pane.hidden || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 24;
    pane.hidden = !show;
    const trackEnglish = lang === 'en' && show && state?.english_publications?.length;
    if (trackEnglish) englishNodes = {feed, finals: [], draft: null, draftOffset: 0};

    let count = 0;
    for (const [index, paragraph] of paragraphs.entries()) {
      const final = paragraph.texts[lang] ?? '';
      const draft = paragraph.draft?.[lang] ?? '';
      if (!final && !draft) continue;

      if (count === rows.length) {
        const row = element('p');
        const label = element('small');
        const finalText = element('span');
        const draftText = element('span', 'provisional');
        row.append(label, finalText, draftText);
        feed.append(row);
        rows.push({row, label, finalText, draftText});
      }
      const {label, finalText, draftText} = rows[count++];
      const type = paragraph.lang === lang ? 'Spoken' : 'Translated';
      setText(label, `${type} · ${paragraph.lang.toUpperCase()}`);
      setText(finalText, final);
      setText(draftText, final && draft ? ' ' + draft : draft);
      if (trackEnglish) {
        if (final) englishNodes.finals[index] = finalText;
        if (draft) {
          englishNodes.draft = draftText;
          englishNodes.draftOffset = final ? 1 : 0;
        }
      }
    }
    while (rows.length > count) rows.pop().row.remove();
    showText(empty, count ? '' : activeStates.includes(state?.state) ? 'Waiting for captions…' : 'Captions will appear here.');
    if (show && follow) feed.scrollTop = feed.scrollHeight;
  }
  scheduleObservation();
}

function visibleCaptionRevisions() {
  const revisions = new Set();
  if (!connected || document.visibilityState !== 'visible' || !englishNodes) return revisions;

  const feed = englishNodes.feed.getBoundingClientRect();
  const viewport = window.visualViewport;
  const viewportLeft = viewport?.offsetLeft ?? 0;
  const viewportTop = viewport?.offsetTop ?? 0;
  const left = Math.max(feed.left, viewportLeft);
  const top = Math.max(feed.top, viewportTop);
  const right = Math.min(feed.right, viewportLeft + (viewport?.width ?? window.innerWidth));
  const bottom = Math.min(feed.bottom, viewportTop + (viewport?.height ?? window.innerHeight));
  const textOffsets = new Map();
  const {pending, accepted, failed} = observation;
  for (const marker of state.english_publications) {
    if (pending.has(marker.revision) || accepted.has(marker.revision) || failed.has(marker.revision)) continue;
    const node = marker.final ? englishNodes.finals[marker.paragraph] : englishNodes.draft;
    if (!node?.firstChild) continue;
    const offset = marker.offset + (marker.final ? 0 : englishNodes.draftOffset);
    if (!textOffsets.has(node)) {
      // Snapshot ranges use code points. DOM ranges use UTF-16 code units.
      const offsets = [0];
      for (const character of node.textContent) offsets.push(offsets.at(-1) + character.length);
      textOffsets.set(node, offsets);
    }
    const offsets = textOffsets.get(node);
    if (offset + marker.length >= offsets.length) continue;
    const range = document.createRange();
    range.setStart(node.firstChild, offsets[offset]);
    range.setEnd(node.firstChild, offsets[offset + marker.length]);
    const rects = Array.from(range.getClientRects()).filter(({width, height}) => width > 0 && height > 0);
    if (rects.length && rects.every((rect) => rect.left >= left && rect.top >= top &&
        rect.right <= right && rect.bottom <= bottom)) revisions.add(marker.revision);
  }
  return revisions;
}

async function acknowledgeCaption(receipts, revision, page) {
  const {run, pending, accepted, failed} = receipts;
  pending.add(revision);
  try {
    const response = await fetch('/api/caption-observation', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({run, revision, page}),
    });
    if (response.ok) {
      accepted.add(revision);
      return;
    }
  } catch {
    // Observation failures stay separate from meeting commands and captions.
  } finally {
    pending.delete(revision);
  }
  failed.add(revision);
}

function observePaint() {
  observationFrame = null;
  const visible = visibleCaptionRevisions();
  for (const revision of visible) {
    if (!paintCandidates.has(revision)) continue;
    visible.delete(revision);
    acknowledgeCaption(observation, revision, pageId);
  }
  paintCandidates = visible;
  // Two consecutive callbacks give the still-present caption a chance to paint between them.
  if (paintCandidates.size) observationFrame = requestAnimationFrame(observePaint);
}

function scheduleObservation() {
  if (observation?.run !== state?.run) {
    observation = {run: state?.run, pending: new Set(), accepted: new Set(), failed: new Set()};
    paintCandidates.clear();
  }
  // Retry after an external update so observing another caption cannot drive a retry loop.
  observation?.failed.clear();
  if (!connected || document.visibilityState !== 'visible') {
    paintCandidates.clear();
    return;
  }
  if (observationFrame === null && englishNodes) {
    pageId ??= globalThis.crypto?.randomUUID?.();
    if (pageId) observationFrame = requestAnimationFrame(observePaint);
  }
}

function render() {
  const phase = state?.state;
  const active = activeStates.includes(phase);
  const blocked = !connected || Boolean(pending);
  const configBlocked = blocked || phase === 'stopping';
  const options = pending?.action === 'config' && pending.run === state?.run ? pending.options : settings;
  const items = sources.some((item) => item.id === settings.source) ? sources : [
    ...sources,
    {id: settings.source, label: settings.source === 'demo' ? demoLabel : settings.source},
  ];

  selectOptions(source, items, settings.source);
  source.disabled = blocked || active || !sourcesLoaded;
  for (const input of allowed) {
    input.checked = options.allowed.includes(input.value);
    input.disabled = blocked || active || options.allowed.length === (input.checked ? 1 : 2);
  }
  selectOptions(lock, [{id: '', label: 'Automatic'}, ...options.allowed.map((id, index) => ({
    id, label: `${languages[id].option} (Alt+${index + 1})`,
  }))], options.lock ?? '');
  lock.disabled = configBlocked;
  for (const input of sidePanes) {
    input.checked = options.panes.includes(input.value);
    input.disabled = configBlocked;
  }
  mode.value = options.mode;
  mode.disabled = configBlocked;
  device.disabled = blocked || active;
  debug.disabled = blocked || active;
  action.disabled = blocked || phase === 'stopping' || (!active && !sourcesLoaded);
  setText(action, phase === 'stopping' || pending?.action === 'stop' ? 'Stopping…'
    : active ? 'Stop meeting' : pending?.action === 'start' ? 'Starting…' : 'Start meeting');

  status.dataset.state = connected ? phase : 'connecting';
  setText(statusLabel, connected ? statusLabels[phase] : interrupted ? 'Reconnecting…' : 'Connecting…');
  showText(message, phase === 'error' ? '' : state?.detail ?? '');
  showText(error, [requestError, phase === 'error' ? state.detail : ''].filter(Boolean).join(' '));
  const sourceDescription = settings.source === 'demo' ? 'The guided demo plays scripted captions.'
    : 'This source uses local speech recognition and translation.';
  const previousSource = state?.run && !active && state.source !== settings.source ? state.source : null;
  const previousDescription = previousSource === 'demo' ? 'The displayed captions came from the scripted demo.'
    : previousSource ? 'The displayed captions used local speech recognition and translation.' : '';
  setText(sourceNote, [previousDescription, sourceDescription, sourceError || sourceWarning].filter(Boolean).join(' '));
  refreshSources.hidden = active && !sourceError;
  refreshSources.disabled = findingSources;
  download.hidden = !state?.export;
  if (state?.export) download.download = `${state.run}-transcript.md`;

  renderCaptions(options.panes);
}

function chooseAvailableSetupSource() {
  if (sourcesLoaded && !activeStates.includes(state?.state) && !sources.some((item) => item.id === settings.source)) {
    settings.source = sources[0]?.id ?? 'demo';
  }
}

function receiveState(next, fresh = false) {
  if (!fresh && state && next.revision < state.revision) return;
  const joiningSaved = next.run && next.run !== state?.run && !editedSetup;
  const finishing = next.run === state?.run && activeStates.includes(state.state);
  if (activeStates.includes(next.state) || joiningSaved || finishing) {
    settings = {...next.options, source: next.source};
  }
  state = next;
  chooseAvailableSetupSource();
  render();
}

async function json(url, init) {
  const response = await fetch(url, init);
  const body = await response.json().catch(() => null);
  if (!response.ok || !body) throw new Error(body?.error || `Server request failed (${response.status}).`);
  return body;
}

async function findSources() {
  if (findingSources) return;
  findingSources = true;
  render();
  try {
    const list = await json('/api/sources');
    sources = list.sources;
    sourcesLoaded = true;
    sourceWarning = list.warning;
    sourceError = '';
    chooseAvailableSetupSource();
  } catch {
    sourceError = 'Could not load audio sources.';
  } finally {
    findingSources = false;
    render();
  }
}

async function request(operation, body) {
  pending = operation;
  requestError = '';
  const connection = streamConnection;
  render();
  try {
    const next = await json(`/api/${operation.action}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    if (connection === streamConnection) receiveState(next);
  } catch (failure) {
    requestError = failure.message;
  } finally {
    pending = undefined;
    render();
  }
}

function changeOptions(change) {
  if (state?.state === 'loading' || state?.state === 'listening') {
    const options = {...state.options, ...change};
    request({action: 'config', run: state.run, options}, {...options, run: state.run});
  } else {
    settings = {...settings, ...change};
    editedSetup = true;
    requestError = '';
    render();
  }
}

source.addEventListener('change', () => changeOptions({source: source.value}));
for (const input of allowed) {
  input.addEventListener('change', () => {
    const selected = allowed.filter((checkbox) => checkbox.checked).map((checkbox) => checkbox.value);
    changeOptions({allowed: selected, lock: selected.includes(settings.lock) ? settings.lock : null});
  });
}
for (const input of sidePanes) {
  input.addEventListener('change', () => {
    const selected = sidePanes.filter((checkbox) => checkbox.checked).map((checkbox) => checkbox.value);
    changeOptions({panes: order.filter((lang) => lang === 'en' || selected.includes(lang))});
  });
}
lock.addEventListener('change', () => changeOptions({lock: lock.value || null}));
mode.addEventListener('change', () => changeOptions({mode: mode.value}));
document.addEventListener('keydown', (event) => {
  if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.repeat || lock.disabled) return;
  const digit = /^(?:Digit|Numpad)([012])$/.exec(event.code)?.[1] ?? event.key;
  if (!/^[012]$/.test(digit)) return;
  const language = digit === '0' ? null : settings.allowed[Number(digit) - 1];
  if (language === undefined) return;
  event.preventDefault();
  if (language !== settings.lock) changeOptions({lock: language});
});
action.addEventListener('click', () => {
  if (activeStates.includes(state.state)) {
    request({action: 'stop'}, {run: state.run});
  } else {
    request({action: 'start'}, {...settings, device: device.value, debug: debug.checked});
  }
});
refreshSources.addEventListener('click', findSources);
document.addEventListener('visibilitychange', scheduleObservation);
window.addEventListener('scroll', scheduleObservation, {capture: true, passive: true});
window.addEventListener('resize', scheduleObservation);
window.visualViewport?.addEventListener('scroll', scheduleObservation);
window.visualViewport?.addEventListener('resize', scheduleObservation);

const stream = new EventSource('/api/events');
stream.onopen = () => {
  firstSnapshot = true;
  streamConnection += 1;
  if (interrupted) findSources();
};
stream.onmessage = (event) => {
  const next = JSON.parse(event.data);
  connected = true;
  receiveState(next, firstSnapshot);
  firstSnapshot = false;
};
stream.onerror = () => {
  connected = false;
  interrupted = true;
  render();
};
findSources();
