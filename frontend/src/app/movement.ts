import { Component, computed, effect, inject, input, output, signal, untracked } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { API } from './api-url';
import { Lang } from './i18n';
import { MOVEMENT_TEXT, PATTERNS } from './movement-text';

type Value = string | number;
type Code = Record<string, Value>;
export interface MoveEvent {
  id: string; regions: string[]; laterality: string; start: number; end: number; duration: number; peak?: number;
  direction?: number | null; vertical?: string; level?: number | null; kinesphere?: number | null; trajectory?: number | null;
  amplitude?: number | null; extension?: number | null; speed?: number | null; acceleration?: number | null; turns?: number;
  phrasing?: number | null; coordination?: number | null; initiation?: string; symmetry?: string | null;
  visibility?: number; tracked?: number; confidence?: number; patterns: string[]; limits: string[]; cues?: string[]; head?: string;
}
export interface MovementResult {
  events: MoveEvent[]; observed: Record<string, number>; versions: { codebook: string; algorithm: string; model: string };
  profile: Record<string, any>;
}
interface View {
  recording: Record<string, string>; mine: Record<string, Code>; others: Record<string, number>;
  compare: Record<string, Record<string, Code>>; coders: string[];
  added: Record<string, { regions: string[]; laterality: string; start: number; end: number }>;
  agreement: Record<string, { events: number; same: number; alpha: number | null }>;
}
interface Baseline { speaker: string | null; setting?: string; comparable: number; elsewhere: number; needed: number; checked: number;
  profile: Record<string, any>; z: Record<string, { value: number; mean: number; sd: number; n: number; z: number | null }>; }

interface Learned { examples: number; rejected: number; needed: number; needed_each: number; accuracy: number | null; ready: boolean;
  advice: Record<string, number>; }

const FORM = ['direction', 'level', 'kinesphere', 'trajectory', 'coordination', 'initiation'];
const REGIONS = ['HD', 'TR', 'RA', 'LA', 'RH', 'LH', 'LE', 'RE'];
const OPTIONS: Record<string, Value[]> = {
  direction: [1, 2, 3, 4, 5, 6, 7, 8, 9], level: [1, 2, 3], kinesphere: [1, 2, 3], trajectory: [1, 2, 3, 4], coordination: [1, 2, 3],
  initiation: ['unclear', ...REGIONS], phrasing: [1, 2, 3, 4, 5], confidence: [0, 1, 2],
  gesture: ['iconic', 'metaphoric', 'deictic', 'beat', 'emblem', 'regulator', 'adaptor'], status: ['supported', 'possible', 'undetermined'],
  setting: ['podium', 'seated_address', 'interview', 'press_conference', 'debate', 'rally', 'meeting', 'other'],
  view: ['single', 'several', 'moving'], permission: ['public_broadcast', 'consent', 'other_basis'],
};
const PAGE = 30;

/** The movement events of one video: a person checks and codes what the computer proposed.
 *  Proposals, people's codes and interpretations stay separate, as the framework requires. */
@Component({ selector: 'app-movement', templateUrl: './movement.html', styleUrls: ['./video.css', './movement.css'] })
export class MovementPanel {
  private http = inject(HttpClient);
  lang = input.required<Lang>();
  data = input.required<MovementResult>();
  source = input<{ fps: number | null; width: number; height: number; sampled_fps: number } | null>(null);
  videoId = input.required<string>();
  job = input('');
  length = input(0);
  now = input(0);
  speaker = input('');               // whose profile the video is in, if any
  speakerName = input('');
  play = output<{ from: number; to: number }>();

  t = computed(() => MOVEMENT_TEXT[this.lang()]);
  patterns = computed(() => PATTERNS[this.lang()]);
  patternIds = Object.keys(PATTERNS.en);
  readonly form = FORM;
  readonly options = OPTIONS;
  readonly regions = REGIONS;
  readonly effort = ['weight', 'space', 'time', 'flow', 'expansion', 'rising', 'spreading', 'advancing'];
  readonly scale = [-2, -1, 0, 1, 2];
  readonly tiles = ['gpm', 'gpm_right', 'gpm_left', 'gpm_both', 'head_pm', 'duration', 'amplitude', 'bilateral'];
  readonly filters = ['all', 'todo', 'done', 'doubt'];

  coder = signal(localStorage.getItem('cortex_coder') ?? '');
  blind = signal(false);
  filter = signal('all');
  shown = signal(PAGE);
  view = signal<View | null>(null);
  open = signal<MoveEvent | null>(null);
  draft = signal<Record<string, Value | undefined>>({});
  message = signal('');
  error = signal('');
  details = signal<Record<string, string | undefined>>({});
  detailsMsg = signal('');
  base = signal<Baseline | null>(null);
  learned = signal<Learned | null>(null);
  /** The figures after people's checks, once the video is on file. */
  profile = computed(() => this.base()?.profile ?? this.data().profile);
  rawMsg = signal('');

  constructor() {
    effect(() => {  // another video, or another coder: fetch what they may see
      const id = this.videoId(), coder = this.coder();
      untracked(() => this.load(id, coder));
    });
    effect(() => { this.videoId(); untracked(() => { this.close(); this.shown.set(PAGE); this.advise(); }); });
    effect(() => { this.videoId(); this.speaker(); untracked(() => this.compare()); });
  }

  private load(id: string, coder: string) {
    this.http.get<View>(`${API}/movement/${id}`, { params: { coder } }).subscribe({
      next: (v) => { if (id === this.videoId() && coder === this.coder()) { this.view.set(v); this.details.set({ ...v.recording }); } },
      error: () => {},
    });
  }

  setCoder(e: Event) {
    const v = (e.target as HTMLInputElement).value.trim();
    if (v && !/^[A-Za-z0-9_-]{1,12}$/.test(v)) { this.error.set(this.t()['err_code-coder']); return; }
    this.error.set(''); this.close(); this.coder.set(v);
    localStorage.setItem('cortex_coder', v);
  }

  // --- The list -------------------------------------------------------------
  events = computed<MoveEvent[]>(() => {
    const added = Object.entries(this.view()?.added ?? {}).map(([id, e]) => (
      { id, ...e, duration: +(e.end - e.start).toFixed(2), patterns: [], limits: [] } as MoveEvent));
    return [...this.data().events, ...added].sort((a, b) => a.start - b.start);
  });
  listed = computed(() => {
    const f = this.filter(), mine = this.view()?.mine ?? {};
    return this.events().filter((e) => f === 'all' || (f === 'done' ? !!mine[e.id] : f === 'doubt' ? this.doubtful(e) : !mine[e.id] && !this.doubtful(e)));
  });
  doubtful(e: MoveEvent): boolean { return e.limits.includes('tracking_jump'); }
  mine(e: MoveEvent): Code | undefined { return this.view()?.mine[e.id]; }

  part(e: MoveEvent): string {
    const t = this.t();
    return e.head ? t[e.head] : e.regions.length > 1 ? t['BA'] : t[e.regions[0]];
  }
  summary(e: MoveEvent): string {
    if (e.head || e.direction == null) return '';
    const t = this.t(), way = e.vertical === 'up' || e.vertical === 'down' ? t[e.vertical] : '';
    return [e.direction === 9 && way ? '' : t['direction_' + e.direction], way].filter(Boolean).join(this.lang() === 'ar' ? '، ' : ', ');
  }
  facts(e: MoveEvent): string {
    const t = this.t(), parts = [this.summary(e)];
    for (const k of ['level', 'kinesphere', 'trajectory', 'phrasing', 'coordination']) {
      const v = (e as any)[k];
      if (v != null) parts.push(`${t[k]}: ${t[k + '_' + v]}`);
    }
    if (e.symmetry) parts.push(t[e.symmetry]);
    return parts.filter(Boolean).join(' · ');
  }
  quality(e: MoveEvent): string {
    return [this.t()['conf'].replace('{n}', String(e.confidence)),
      this.t()['seenShare'].replace('{n}', Math.round(100 * (e.tracked ?? 0)) + '%')].join(' · ');
  }
  words(keys: string[]): string { return keys.map((k) => this.t()[k]).join(this.lang() === 'ar' ? '، ' : ', '); }
  suggested(e: MoveEvent): string {
    return this.t()['suggested'].replace('{p}', e.patterns.map((p) => this.patterns()[p][0]).join(this.lang() === 'ar' ? '، ' : ', '));
  }

  // --- Coding one event -------------------------------------------------------
  pick(e: MoveEvent) {
    this.open.set(e); this.message.set(''); this.error.set('');
    const saved = this.mine(e);
    this.draft.set(saved ? { ...saved } : this.blank(e));
    this.watch();
  }
  private blank(e: MoveEvent): Code {
    const d: Code = { start: e.start, end: e.end };
    if (!this.blind()) for (const k of [...FORM, 'phrasing']) if ((e as any)[k] != null) d[k] = (e as any)[k];
    return d;
  }
  setBlind(e: Event) { this.blind.set((e.target as HTMLInputElement).checked); this.close(); }
  close() { this.open.set(null); this.draft.set({}); }
  watch() {
    const d = this.draft(), e = this.open();
    if (e) this.play.emit({ from: Math.max(0, +(d['start'] ?? e.start) - 0.4), to: +(d['end'] ?? e.end) + 0.4 });
  }

  add() {
    if (!this.coder()) { this.error.set(this.t()['needCoder']); return; }
    const start = +this.now().toFixed(1);
    this.open.set({ id: 'new', regions: ['TR'], laterality: 'C', start, end: start + 1, duration: 1, patterns: [], limits: [] });
    this.draft.set({ start, end: +(start + 1).toFixed(1), verdict: 'confirmed' });
    this.message.set(''); this.error.set('');
  }
  setRegion(ev: Event) {
    const r = (ev.target as HTMLSelectElement).value;
    this.open.update((e) => e && { ...e, regions: [r], laterality: r[0] === 'R' ? 'R' : r[0] === 'L' ? 'L' : 'C' });
  }

  set(key: string, v: Value | null) {
    this.draft.update((d) => { const n = { ...d }; if (v === null || v === '') delete n[key]; else n[key] = v; return n; });
  }
  /** A choice list or text box changed; codes that are numbers stay numbers. */
  take(key: string, ev: Event) {
    const raw = (ev.target as HTMLInputElement).value;
    const code = OPTIONS[key]?.find((o) => String(o) === raw);
    this.set(key, key === 'start' || key === 'end' ? (raw === '' ? null : +raw) : code ?? raw);
  }
  here(key: string) { this.set(key, +this.now().toFixed(2)); }
  optionName(key: string, v: Value): string { return key === 'initiation' && v !== 'unclear' ? this.t()[v] : this.t()[`${key}_${v}`]; }
  showForm = computed(() => { const v = this.draft()['verdict']; return v === 'corrected' || (v === 'confirmed' && (this.blind() || !!this.open()?.id.match(/^(new|M-)/))); });
  isReal = computed(() => ['confirmed', 'corrected'].includes(String(this.draft()['verdict'])));

  save() {
    const e = this.open();
    if (!e) return;
    if (!this.coder()) { this.error.set(this.t()['needCoder']); return; }
    let code = { ...this.draft() };
    delete code['codebook']; delete code['saved'];
    if (code['verdict'] === 'rejected') code = { verdict: 'rejected', ...(code['note'] ? { note: code['note'] } : {}) };
    // The measurements go along, so later videos can learn from this decision.
    let event = { ...e };
    if (e.id === 'new') {
      const start = +(code['start'] ?? e.start), end = +(code['end'] ?? e.end);
      event = { ...event, start, end, id: `M-${e.regions[0]}-${String(Math.round(start * 10)).padStart(5, '0')}` };
    }
    const id = this.videoId();
    this.error.set(''); this.message.set('');
    this.http.put<View>(`${API}/movement/${id}/codes`, { coder: this.coder(), event, code }).subscribe({
      next: (v) => {
        if (id !== this.videoId()) return;
        this.view.set(v); this.message.set(this.t()['saved']);
        this.compare(); this.advise();
        const kept = this.events().find((x) => x.id === event.id);
        if (kept) this.open.set(kept);
      },
      error: (x) => this.error.set(this.reason(x)),
    });
  }
  withdraw() {
    const e = this.open(), id = this.videoId();
    if (!e) return;
    this.http.delete<View>(`${API}/movement/${id}/codes/${e.id}`, { params: { coder: this.coder() } }).subscribe({
      next: (v) => { if (id === this.videoId()) { this.view.set(v); this.close(); this.compare(); this.advise(); } }, error: (x) => this.error.set(this.reason(x)),
    });
  }
  private reason(x: any): string {
    const d = x?.error?.detail;
    return (typeof d === 'string' && (this.t()['err_' + d] || (x.status === 409 && d))) || this.t()['err'];
  }
  compared = computed(() => {
    const e = this.open();
    return e ? Object.entries(this.view()?.compare[e.id] ?? {}).map(([coder, c]) => ({ coder, text: this.codeText(c) })) : [];
  });
  private codeText(c: Code): string {
    const t = this.t();
    return [t['verdict_' + c['verdict']], ...[...FORM, 'gesture', 'phrasing'].filter((k) => c[k] != null).map((k) => `${t[k]}: ${this.optionName(k, c[k])}`),
      ...this.effort.filter((k) => c[k] != null).map((k) => `${t[k]}: ${c[k]}`), c['pattern'] ? this.patterns()[c['pattern']][0] : ''].filter(Boolean).join(' · ');
  }
  agreement = computed(() => Object.entries(this.view()?.agreement ?? {}).map(([key, a]) => ({ key, ...a })));
  fieldName(key: string): string { return key === 'verdict' ? this.t()['a_verdict'] : this.t()[key]; }
  alphaNote(a: number | null, events: number): string { return this.t()[events < 10 ? 'a_few' : a === null ? 'a_undefined' : a >= 0.8 ? 'a_ok' : a >= 0.67 ? 'a_mid' : 'a_low']; }

  // --- Profile and baseline ---------------------------------------------------
  num(key: string, v: number | null | undefined): string {
    return v == null ? '' : key === 'bilateral' ? Math.round(100 * v) + '%' : v.toFixed(key === 'duration' || key === 'amplitude' ? 2 : 1);
  }
  shares(key: string, code: string): { name: string; pct: number }[] {
    const s: Record<string, number> | null = this.profile()[key];
    return s ? Object.entries(s).filter(([, v]) => v > 0).map(([k, v]) => ({ name: this.t()[`${code}_${k}`], pct: Math.round(100 * v) })) : [];
  }
  private compare() {
    const id = this.videoId();
    if (!this.speaker()) { this.base.set(null); return; }
    this.http.get<Baseline>(`${API}/movement/${id}/compare`).subscribe({
      next: (b) => { if (id === this.videoId()) this.base.set(b.speaker ? b : null); }, error: () => {} });
  }

  // --- Learning from people's checks --------------------------------------------
  private advise() {
    const id = this.videoId();
    this.http.post<Learned>(`${API}/movement/advice`, { events: this.data().events }).subscribe({
      next: (l) => { if (id === this.videoId()) this.learned.set(l); }, error: () => {} });
  }
  learnText(l: Learned): string {
    const key = l.ready ? 'learnReady' : l.accuracy === null ? 'learnWait' : 'learnWeak';
    return this.t()[key].replace('{n}', String(l.needed)).replace('{m}', String(l.needed_each)).replace('{a}', String(l.examples))
      .replace('{b}', String(l.rejected)).replace('{p}', Math.round(100 * (l.accuracy ?? 0)) + '%');
  }
  /** Advice on an event nobody here has decided yet; hidden when coding without the proposal. */
  advice(e: MoveEvent): string {
    const a = this.learned()?.advice[e.id];
    return a === undefined || this.blind() || this.mine(e) ? '' : a <= 0.2 ? 'adviceNo' : a >= 0.8 ? 'adviceYes' : '';
  }
  zRows = computed(() => Object.entries(this.base()?.z ?? {}).map(([key, z]) => ({ key, ...z })));
  signed(z: number | null): string { return z === null ? '–' : (z > 0 ? '+' : z < 0 ? '−' : '') + Math.abs(z).toFixed(1); }

  // --- Recording details ------------------------------------------------------
  detail(key: string, ev: Event) { const v = (ev.target as HTMLInputElement).value; this.details.update((d) => ({ ...d, [key]: v })); this.detailsMsg.set(''); }
  saveDetails() {
    this.http.put<Record<string, string>>(`${API}/movement/${this.videoId()}/recording`, this.details()).subscribe({
      next: (d) => { this.details.set(d); this.detailsMsg.set(this.t()['saved']); this.compare(); },
      error: (x) => this.detailsMsg.set(this.reason(x)) });
  }

  // --- Export -----------------------------------------------------------------
  exportEvents() {
    const kin = ['peak', 'direction', 'vertical', 'level', 'kinesphere', 'trajectory', 'amplitude', 'extension', 'speed', 'acceleration', 'turns',
      'coordination', 'initiation', 'symmetry', 'phrasing', 'visibility', 'tracked', 'confidence'];
    const human = ['verdict', 'start', 'end', 'laterality', ...FORM, 'phrasing', ...this.effort, 'carving', 'shape_flow', 'gesture', 'pattern', 'status',
      'context', 'evidence', 'alternatives', 'confidence', 'note', 'codebook', 'saved'];
    const rec = ['source', 'date', 'setting', 'view', 'permission', 'limitations'], v = this.data().versions, src = this.source();
    const head = ['video_id', 'person_id', 'event_id', 'coder_id', 'codebook_version', 'algorithm_version', 'model_version', 'start_time', 'end_time', 'duration',
      'transcript_timecode', 'body_region', 'laterality', ...kin.map((k) => 'proposed_' + k), 'tracking_limits', 'source_type', 'review_status',
      ...human.map((k) => 'coded_' + k), ...rec.map((k) => 'recording_' + k), 'recording_fps', 'recording_width', 'recording_height', 'recording_duration'];
    const rows = this.events().map((e) => {
      const c = this.mine(e);
      return [this.videoId(), 'P1', e.id, c ? this.coder() : '', v.codebook, v.algorithm, v.model, e.start, e.end, e.duration, '', e.regions.join('+'), e.laterality,
        ...kin.map((k) => (e as any)[k]), e.limits.join(' '), e.id.startsWith('M-') ? 'human' : 'computer_proposed', c ? 'HUMAN_REVIEWED' : 'HUMAN_REVIEW_REQUIRED',
        ...human.map((k) => c?.[k]), ...rec.map((k) => this.view()?.recording[k]), src?.fps, src?.width, src?.height, this.length()];
    });
    const cell = (x: unknown) => {
      let s = x == null ? '' : String(x);
      if (typeof x === 'string' && /^[=+\-@\t\r]/.test(s)) s = "'" + s;  // text a spreadsheet would run as a formula
      return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    this.download(new Blob(['\ufeff' + [head, ...rows].map((r) => r.map(cell).join(',')).join('\r\n') + '\r\n'], { type: 'text/csv' }), 'events');
  }
  exportRaw() {
    this.rawMsg.set('');
    this.http.get(`${API}/video/${this.job()}/landmarks.csv`, { responseType: 'blob' }).subscribe({
      next: (b) => this.download(b, 'landmarks'), error: () => this.rawMsg.set(this.t()['rawGone']) });
  }
  private download(blob: Blob, what: string) {
    const a = document.createElement('a'), url = URL.createObjectURL(blob);
    a.href = url; a.download = `cortex-${what}-${this.videoId()}.csv`; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  versions(): string { const v = this.data().versions; return this.t()['versions'].replace('{c}', v.codebook).replace('{a}', v.algorithm).replace('{m}', v.model); }
  fill(key: string, a: number, b = 0): string { return this.t()[key].replace('{n}', String(a)).replace('{m}', String(b)); }
  clock(t: number): string { return `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, '0')}`; }
}
