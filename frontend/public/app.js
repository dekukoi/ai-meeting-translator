const languages = {
  it: {name: 'Italiano', option: 'Italian'},
  en: {name: 'English', option: 'English'},
  vi: {name: 'Tiếng Việt', option: 'Vietnamese'},
};
const order = Object.keys(languages);
const roleLabels = {shared: 'Shared', other: 'Other speaker', mine: 'You'};
const defaultRoles = {other: 'it', shared: 'en', mine: 'vi'};
const defaultTranslations = {other: true, mine: true};
const presentationKey = 'meeting-caption-presentation';
const languageOptions = order.map((id) => ({id, label: languages[id].option}));
const activeStates = ['loading', 'listening', 'stopping'];
const statusLabels = {
  idle: 'Ready', loading: 'Loading models', listening: 'Listening',
  stopping: 'Stopping', finished: 'Finished', error: 'Meeting error',
};
const demoLabel = 'Guided demo · scripted captions';
const audioKinds = {
  desktop: {label: 'Desktop Audio', direction: 'output', automatic: 'pulse:@DEFAULT_MONITOR@'},
  mic: {label: 'Microphone', direction: 'input', automatic: 'pulse:@DEFAULT_SOURCE@'},
};
const modelSetupMessages = {
  'model-files': 'Set up the local Whisper and NLLB model files to use recordings or live audio.',
  'python-packages': 'Install the Python inference packages to use recordings or live audio.',
};

const byId = (id) => document.getElementById(id);
const source = byId('source');
const audioDevice = byId('audio-device');
const audioDeviceField = byId('audio-device-field');
const audioDeviceLabel = byId('audio-device-label');
const audioDeviceNote = byId('audio-device-note');
const activeSource = byId('active-source');
const languageSelects = {other: byId('other-language'), shared: byId('shared-language'), mine: byId('my-language')};
const lock = byId('lock');
const mode = byId('mode');
const device = byId('device');
const action = byId('action');
const stop = byId('stop');
const setupPanel = byId('meeting-setup');
const captionPanel = byId('caption-settings');
const openSetup = byId('open-setup');
const openCaptions = byId('open-caption-settings');
const timingNote = byId('timing-note');
const status = byId('status');
const statusLabel = status.querySelector('span');
const message = byId('message');
const error = byId('error');
const sourceNote = byId('source-note');
const modelSetup = byId('model-setup');
const modelIssue = byId('model-issue');
const useDemo = byId('use-demo');
const refreshSources = byId('refresh-sources');
const download = byId('export');
const board = byId('board');
const emptyBoard = byId('empty-board');
const emptyHint = byId('empty-hint');

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

const panes = Object.entries(roleLabels).map(([role, name]) => {
  const pane = element('section', 'pane');
  pane.dataset.role = role;
  const header = element('header', 'pane-header');
  const title = element('div');
  const heading = element('h3');
  title.append(heading, element('p', 'pane-role', name));
  header.append(title);
  let filter;
  if (role !== 'shared') {
    filter = element('input');
    filter.type = 'checkbox';
    const label = element('label', 'translation-filter');
    label.append(filter, element('span', '', 'Translations'));
    header.append(label);
  }
  const feed = element('div', 'feed');
  feed.tabIndex = 0;
  const empty = element('p', 'empty');
  feed.append(empty);
  pane.append(header, feed);
  board.append(pane);
  return {role, pane, heading, filter, feed, empty, rows: []};
});

let settings = {
  source: audioKinds.desktop.automatic, allowed: ['it', 'vi'], panes: [...order], lock: null, mode: 'live',
  roles: defaultRoles,
};
let presentation;
const savedDevices = {};
let openPanel = 'setup';
let focusAfterStop = false;
let editedSetup = false;
let state;
let sources = [];
let defaultDevices = {};
let sourcesLoaded = false;
let findingSources = false;
let sourceWarning = '';
let sourceError = '';
let modelSetupIssue;
let sourceToRestore;
let unavailableSource;
let requestError = '';
let pending;
let connected = false;
let interrupted = false;
let streamConnection = 0;
let firstSnapshot = true;
let englishPanes = [];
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

function rolesForRun({run, options}) {
  const [first, second] = options.allowed;
  const selectedShared = presentation?.run === run ? presentation.shared : null;
  const shared = options.panes.includes(selectedShared) ? selectedShared : 'en';
  return {other: second ? first : null, shared, mine: second ?? first};
}

function loadPresentation(run) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(presentationKey));
    if (saved?.run === run) return saved;
  } catch {
    // The current tab can still render captions when storage is unavailable.
  }
}

function savePresentation(next) {
  presentation = next;
  try {
    sessionStorage.setItem(presentationKey, JSON.stringify(next));
  } catch {
    // Keep the current preferences in memory.
  }
}

function optionsForRoles(options, roles) {
  const allowed = [roles.other, roles.mine].filter(Boolean);
  return {
    allowed, panes: order.filter((lang) => lang === 'en' || Object.values(roles).includes(lang)),
    lock: allowed.includes(options.lock) ? options.lock : null,
    mode: options.mode,
  };
}

function renderCaptions(options, roles) {
  const paragraphs = captionParagraphs();
  const translations = presentation?.run === state?.run ? presentation?.translations : null;
  englishPanes = [];
  for (const {role, pane, heading, filter, feed, empty, rows} of panes) {
    const lang = roles[role];
    const follow = pane.hidden || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 24;
    pane.hidden = !options.panes.includes(lang);
    if (pane.hidden) continue;
    pane.dataset.lang = lang;
    heading.lang = lang;
    setText(heading, languages[lang].name);
    pane.setAttribute('aria-label', `${roleLabels[role]} · ${languages[lang].option}`);
    feed.setAttribute('aria-label', `${roleLabels[role]} · ${languages[lang].option} captions`);
    if (filter) {
      filter.checked = translations?.[role] ?? true;
      filter.disabled = !state?.run;
      filter.setAttribute('aria-label', `Show translations in ${languages[lang].option} · ${roleLabels[role]}`);
    }
    const english = lang === 'en' && state?.english_publications?.length
      ? {feed, finals: [], draft: null, draftOffset: 0} : null;
    if (english) englishPanes.push(english);

    let count = 0;
    for (const [index, paragraph] of paragraphs.entries()) {
      const spoken = paragraph.lang === lang;
      if (!spoken && filter && !filter.checked) continue;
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
      const {row, label, finalText, draftText} = rows[count++];
      const author = paragraph.lang === roles.other ? 'other' : paragraph.lang === roles.mine ? 'mine' : '';
      row.dataset.author = author;
      const provenance = `${spoken ? 'Spoken in' : 'Translated from'} ${languages[paragraph.lang].option}`;
      setText(label, author ? `${provenance} · ${roleLabels[author]}` : provenance);
      finalText.lang = draftText.lang = lang;
      setText(finalText, final);
      setText(draftText, final && draft ? ' ' + draft : draft);
      if (english) {
        if (final) english.finals[index] = finalText;
        if (draft) {
          english.draft = draftText;
          english.draftOffset = final ? 1 : 0;
        }
      }
    }
    while (rows.length > count) rows.pop().row.remove();
    showText(empty, count ? '' : activeStates.includes(state?.state) ? 'Waiting for captions…' : 'Captions will appear here.');
    if (follow) feed.scrollTop = feed.scrollHeight;
  }
  scheduleObservation();
}

function canObserveCaptions() {
  return connected && document.visibilityState === 'visible' && pending?.action !== 'start';
}

function visibleCaptionRevisions() {
  const revisions = new Set();
  if (!canObserveCaptions()) return revisions;
  for (const english of englishPanes) collectVisibleEnglish(english, revisions);
  return revisions;
}

function collectVisibleEnglish(english, revisions) {
  const feed = english.feed.getBoundingClientRect();
  const viewport = window.visualViewport;
  const viewportLeft = viewport?.offsetLeft ?? 0;
  const viewportTop = viewport?.offsetTop ?? 0;
  const left = Math.max(feed.left, viewportLeft);
  const top = Math.max(feed.top, viewportTop);
  const right = Math.min(feed.right, viewportLeft + (viewport?.width ?? window.innerWidth));
  const bottom = Math.min(feed.bottom, viewportTop + (viewport?.height ?? window.innerHeight));
  if (left >= right || top >= bottom) return;
  const textOffsets = new Map();
  const {pending, accepted, failed} = observation;
  for (const marker of state.english_publications) {
    if (revisions.has(marker.revision) || pending.has(marker.revision) ||
        accepted.has(marker.revision) || failed.has(marker.revision)) continue;
    const node = marker.final ? english.finals[marker.paragraph] : english.draft;
    if (!node?.firstChild) continue;
    const offset = marker.offset + (marker.final ? 0 : english.draftOffset);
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
  if (!canObserveCaptions()) {
    paintCandidates.clear();
    return;
  }
  if (observationFrame === null && englishPanes.length) {
    pageId ??= globalThis.crypto?.randomUUID?.();
    if (pageId) observationFrame = requestAnimationFrame(observePaint);
  }
}

function describeSource(id) {
  if (id === 'demo') return 'A 16-second preview with scripted captions. No microphone or models needed.';
  if (id.startsWith('clip:')) return 'Uses local speech recognition and translation on a bundled recording.';
  if (sourceKind(id) === 'desktop') return 'Captions sounds your laptop plays, including voices from the call.';
  return 'Captions speech picked up by the selected microphone.';
}

function sourceKind(id) {
  if (id === audioKinds.desktop.automatic || id.endsWith('.monitor')) return 'desktop';
  return id.startsWith('pulse:') ? 'mic' : id;
}

function deviceChoices(kind) {
  return sources.filter((item) => sourceKind(item.id) === kind);
}

function deviceLabel(id) {
  if (!id) return '';
  const label = sources.find((item) => item.id === id)?.label ?? id.replace(/^pulse:/, '');
  return label.replace(/^(?:Speaker monitor · (?:Monitor of )?|Microphone \/ input · )/, '');
}

function availableDevice(kind) {
  const devices = deviceChoices(kind);
  return devices.find(({id}) => id === savedDevices[kind])?.id ??
    devices.find(({id}) => id === audioKinds[kind].automatic)?.id ?? devices[0]?.id;
}

function renderSource(active, disabled) {
  const id = settings.source;
  const kind = sourceKind(id);
  const route = audioKinds[kind];
  const items = Object.entries(audioKinds).filter(([key]) => key === kind || deviceChoices(key).length)
    .map(([key, {label}]) => ({id: key, label}));
  items.push(...sources.filter((item) => !audioKinds[sourceKind(item.id)]));
  if (!items.some((item) => item.id === kind)) items.push({id: kind, label: kind === 'demo' ? demoLabel : kind});
  selectOptions(source, items, kind);
  source.disabled = disabled;
  audioDeviceField.hidden = !route;
  audioDevice.disabled = disabled;
  if (!route) {
    showText(activeSource, active ? items.find((item) => item.id === kind)?.label ?? '' : '');
    return;
  }

  const automatic = id === route.automatic;
  const devices = deviceChoices(kind).map(({id}) => ({
    id, label: id === route.automatic ? 'Automatic (system default)' : deviceLabel(id),
  }));
  if (!devices.some((item) => item.id === id)) {
    devices.push({id, label: automatic ? 'Automatic (system default)' : deviceLabel(id)});
  }
  selectOptions(audioDevice, devices, id);
  setText(audioDeviceLabel, kind === 'desktop' ? 'Output device' : 'Input device');
  const name = deviceLabel(automatic ? defaultDevices[kind] : id);
  const routeLabel = automatic ? `Following system ${route.direction}` : 'Selected device';
  setText(audioDeviceNote, [routeLabel, name].filter(Boolean).join(' · '));
  const capturedName = deviceLabel(state?.capture_source);
  showText(activeSource, active ? [route.label, capturedName, automatic ? 'Automatic' : 'Pinned'].filter(Boolean).join(' · ') : '');
}

function render() {
  const phase = state?.state;
  const active = activeStates.includes(phase);
  const blocked = !connected || Boolean(pending);
  const configBlocked = blocked || phase === 'stopping';
  const options = pending?.action === 'config' && pending.run === state?.run ? pending.options : settings;
  const demoSelected = settings.source === 'demo';
  const runningDemo = state?.source === 'demo';
  const awaitingSource = findingSources && !sources.some((item) => item.id === settings.source);
  const setupBlocked = !sourcesLoaded || awaitingSource;
  const setupMessage = !demoSelected && modelSetupMessages[modelSetupIssue];
  const setupRecovery = phase === 'error' && !demoSelected && !runningDemo;
  const needsModels = phase === 'idle' && setupMessage;

  setupPanel.hidden = active || openPanel !== 'setup';
  captionPanel.hidden = openPanel !== 'captions';
  openSetup.disabled = active;
  openSetup.setAttribute('aria-expanded', String(!setupPanel.hidden));
  openCaptions.disabled = false;
  openCaptions.setAttribute('aria-expanded', String(!captionPanel.hidden));
  renderSource(active, blocked || active || setupBlocked);
  for (const [role, select] of Object.entries(languageSelects)) {
    const choices = role === 'other' ? [...languageOptions, {id: '', label: 'No second language'}] : languageOptions;
    selectOptions(select, choices, settings.roles[role] ?? '');
    select.disabled = blocked || active;
  }
  selectOptions(lock, [{id: '', label: 'Automatic (Alt+0)'}, ...options.allowed.map((id, index) => ({
    id, label: `${languages[id].option} (Alt+${index + 1})`,
  }))], options.lock ?? '');
  lock.disabled = configBlocked;
  mode.value = options.mode;
  mode.disabled = configBlocked;
  setText(timingNote, options.mode === 'live' ? 'Draft translations may change as people speak.'
    : 'Read the source words first, then their translation when the speech chunk ends.');
  device.disabled = blocked || active;
  action.disabled = blocked || active || setupBlocked || Boolean(setupMessage);
  setText(action, pending?.action === 'start' ? 'Starting…' : demoSelected ? 'Start demo' : 'Start meeting');
  stop.hidden = !active;
  stop.disabled = blocked || phase === 'stopping';
  setText(stop, phase === 'stopping' || pending?.action === 'stop' ? 'Stopping…' : runningDemo ? 'Stop demo' : 'Stop meeting');

  status.dataset.state = connected ? needsModels ? 'setup-required' : phase : 'connecting';
  const demoStatus = runningDemo ? {loading: 'Starting demo', listening: 'Playing demo', finished: 'Demo complete'}[phase] : '';
  const phaseLabel = needsModels ? 'Model setup required' : demoStatus || statusLabels[phase];
  setText(statusLabel, connected ? phaseLabel : interrupted ? 'Reconnecting…' : 'Connecting…');
  const previousSource = state?.run && !active && state.source !== settings.source ? state.source : null;
  const previousDescription = previousSource && state?.export ? (previousSource === 'demo'
    ? 'The displayed captions came from the scripted demo.'
    : 'The displayed captions used local speech recognition and translation.') : '';
  const detail = runningDemo && phase === 'loading' ? '' : state?.detail;
  showText(message, [previousDescription, phase === 'error' || detail === 'Transcript saved' ? '' : detail]
    .filter(Boolean).join(' '));
  const meetingError = phase === 'error' ? state.detail : '';
  showText(error, [requestError, meetingError].filter(Boolean).join('\n'));
  const availability = unavailableSource && !sources.some(({id}) => id === unavailableSource)
    ? `${audioKinds[sourceKind(unavailableSource)].label} selection unavailable. Refresh audio sources to check again.` : '';
  setText(sourceNote, [findingSources && !sourcesLoaded ? 'Loading audio sources…' : describeSource(settings.source),
    sourceError || sourceWarning || availability].filter(Boolean).join('\n'));
  modelSetup.hidden = active || !(setupMessage || setupRecovery);
  showText(modelIssue, setupMessage || '');
  useDemo.disabled = blocked;
  refreshSources.hidden = active && !sourceError;
  refreshSources.disabled = findingSources;
  download.hidden = !state?.export;
  if (state?.export) download.download = `${state.run}-transcript.md`;
  board.hidden = !(active || state?.paragraphs.length || state?.draft);
  emptyBoard.hidden = !board.hidden;
  showText(emptyHint, demoSelected ? 'Start the guided demo to see Italian, English, and Vietnamese captions.'
    : setupMessage ? ''
      : 'Start the meeting to see captions from the selected audio source.');

  if (state?.run) renderCaptions(state.options, rolesForRun(state));
  else renderCaptions(settings, settings.roles);
}

function chooseAvailableSetupSource() {
  if (sourcesLoaded && !findingSources && !activeStates.includes(state?.state) &&
      !sources.some((item) => item.id === settings.source)) {
    const kind = sourceKind(settings.source);
    if (audioKinds[kind]) unavailableSource = settings.source;
    settings.source = (audioKinds[kind] && availableDevice(kind)) || 'demo';
  }
}

function receiveState(next, fresh = false) {
  if (!fresh && state && next.revision < state.revision) return;
  if (next.run !== state?.run && next.run !== presentation?.run) presentation = loadPresentation(next.run);
  const newCapture = next.capture_source && next.capture_source !== state?.capture_source;
  const active = activeStates.includes(next.state);
  const wasActive = activeStates.includes(state?.state);
  const joiningSaved = next.run && next.run !== state?.run && !editedSetup;
  const startEnded = pending?.action === 'start' && next.run && next.run !== state?.run && !active;
  const finishing = !active && (wasActive || startEnded);
  if (active || joiningSaved || finishing) {
    settings = {...next.options, source: next.source, roles: rolesForRun(next)};
    const kind = sourceKind(next.source);
    if (audioKinds[kind]) savedDevices[kind] = next.source;
    unavailableSource = undefined;
    // A server-selected input may have appeared after this page last checked for devices.
    sourceToRestore = finishing && !sources.some((item) => item.id === next.source) ? next.source : undefined;
  }
  if (active && (!wasActive || state.run !== next.run)) openPanel = null;
  if (finishing) {
    openPanel = 'setup';
    focusAfterStop ||= startEnded || document.activeElement === stop || captionPanel.contains(document.activeElement);
  }
  state = next;
  if (newCapture && !sources.some(({id}) => id === next.capture_source)) findSources();
  chooseAvailableSetupSource();
  render();
  if (finishing && !pending) returnSetupFocus();
}

function returnSetupFocus() {
  if (focusAfterStop) {
    if (action.disabled) openSetup.focus();
    else action.focus();
  }
  focusAfterStop = false;
}

async function json(url, init) {
  const response = await fetch(url, init);
  const body = await response.json().catch(() => null);
  if (!response.ok || !body) throw new Error(body?.error || `Server request failed (${response.status}).`);
  return body;
}

async function findSources() {
  if (findingSources) return;
  const captureAtRequest = state?.capture_source;
  findingSources = true;
  render();
  try {
    const list = await json('/api/sources');
    sources = list.sources;
    defaultDevices = {desktop: list.default_output, mic: list.default_input};
    sourcesLoaded = true;
    sourceWarning = list.warning;
    sourceError = '';
    modelSetupIssue = list.model_setup_issue;
    if (sourceToRestore && sources.some((item) => item.id === sourceToRestore) && !activeStates.includes(state?.state)) {
      settings.source = sourceToRestore;
    }
    sourceToRestore = undefined;
  } catch {
    sourceError = 'Could not load audio sources. Try refreshing.';
    if (!sourcesLoaded) {
      sources = [{id: 'demo', label: demoLabel}];
      sourcesLoaded = true;
    }
  } finally {
    findingSources = false;
    chooseAvailableSetupSource();
    render();
    const captured = state?.capture_source;
    if (captured && captured !== captureAtRequest && !sources.some(({id}) => id === captured)) findSources();
  }
}

async function request(operation, body) {
  pending = operation;
  requestError = '';
  const connection = streamConnection;
  let startedRun;
  render();
  try {
    const next = await json(`/api/${operation.action}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    if (operation.action === 'start' && (state?.run === operation.run || state?.run === next.run)) {
      startedRun = next.run;
      const translations = presentation?.run === next.run ? presentation.translations : defaultTranslations;
      savePresentation({run: next.run, shared: operation.shared, translations});
      if (state?.run === next.run) settings.roles = rolesForRun(state);
    }
    if (connection === streamConnection) receiveState(next);
  } catch (failure) {
    requestError = failure.message;
  } finally {
    pending = undefined;
    render();
    if (startedRun && startedRun === state?.run && !stop.hidden && !stop.disabled) stop.focus();
    if (stop.hidden) returnSetupFocus();
    if (operation.action === 'stop' && !stop.disabled && !stop.hidden) {
      focusAfterStop = false;
      stop.focus();
    }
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

source.addEventListener('change', () => {
  sourceToRestore = undefined;
  unavailableSource = undefined;
  changeOptions({source: audioKinds[source.value] ? availableDevice(source.value) ?? 'demo' : source.value});
});
audioDevice.addEventListener('change', () => {
  sourceToRestore = undefined;
  unavailableSource = undefined;
  savedDevices[sourceKind(audioDevice.value)] = audioDevice.value;
  changeOptions({source: audioDevice.value});
});
useDemo.addEventListener('click', () => {
  sourceToRestore = undefined;
  unavailableSource = undefined;
  changeOptions({source: 'demo'});
  action.focus();
});
for (const [role, select] of Object.entries(languageSelects)) {
  select.addEventListener('change', () => {
    const previous = settings.roles;
    const roles = {...previous, [role]: select.value || null};
    if (roles.mine === roles.other) {
      if (role === 'mine') roles.other = previous.mine;
      else roles.mine = previous.other ?? order.find((lang) => lang !== roles.other);
    }
    changeOptions({...optionsForRoles(settings, roles), roles});
  });
}
for (const {role, filter} of panes) {
  filter?.addEventListener('change', () => {
    const translations = presentation?.run === state.run ? presentation.translations : defaultTranslations;
    savePresentation({
      run: state.run, shared: rolesForRun(state).shared,
      translations: {...translations, [role]: filter.checked},
    });
    render();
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
openSetup.addEventListener('click', () => {
  openPanel = openPanel === 'setup' ? null : 'setup';
  if (openPanel === 'setup') findSources();
  else render();
});
openCaptions.addEventListener('click', () => {
  openPanel = openPanel === 'captions' ? null : 'captions';
  render();
});
action.addEventListener('click', () => {
  sourceToRestore = undefined;
  const options = optionsForRoles(settings, settings.roles);
  request({action: 'start', run: state?.run, shared: settings.roles.shared},
    {...options, source: settings.source, device: device.value, debug: true});
});
stop.addEventListener('click', () => {
  focusAfterStop = true;
  request({action: 'stop'}, {run: state.run});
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
