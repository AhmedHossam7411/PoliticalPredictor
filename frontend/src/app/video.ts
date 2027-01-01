import { Component, ElementRef, computed, effect, inject, input, output, signal, viewChild } from '@angular/core';
import { HttpClient, HttpEventType } from '@angular/common/http';
import { NgTemplateOutlet } from '@angular/common';
import { Subscription } from 'rxjs';
import { API } from './api-url';
import { LANGS, Lang } from './i18n';
import { MovementPanel, MovementResult } from './movement';
import { MOVEMENT_TEXT } from './movement-text';

interface Measure { unit: string; least: number; coverage: number; usual: number | null; thirds: (number | null)[]; }
interface Moment { measure: string; direction: string; start: number; end: number; peak: number; value: number; usual: number; }
interface VideoResult {
  duration: number; step: number; shots: number; coverage: Record<string, number>;
  measures: Record<string, Measure>; gestures: { per_minute: number; moving_share: number } | null;
  still: number | null; lines: Record<string, (number | null)[]>; moments: Moment[];
  movement?: MovementResult; video_id?: string; speaker?: string | null; source?: { fps: number | null; width: number; height: number; sampled_fps: number };
}
interface VideoText { summary: string; observations: string[]; removed: boolean; model: string; language: string; }
interface Progress { percent?: number; eta_seconds?: number | null; phase?: string; }
interface Job<T> { status: string; result: T | null; error: string; code: number; progress: Progress | null; }
interface Skeleton { points: number[]; t: number[]; frames: ([number, number] | null)[][]; }
interface Row { key: string; unit: string; line: string; zero: number; bands: { x: number; w: number }[]; }

const GROUPS: Record<string, string[]> = {
  face: ['smile', 'brow_lower', 'brow_raise', 'lip_press'],
  head: ['head_turn', 'head_down', 'head_move'],
  body: ['hand_move', 'lean', 'hunch', 'shoulder_tilt'],
};
const TYPES = ['mp4', 'm4v', 'mov', 'webm', 'mkv', 'avi'];
const MAX_BYTES = 500 * 1024 * 1024;
const ROW_H = 36;
const BONES: [number, number, string][] = [[11, 12, '#fff'], [12, 14, '#ff9d2e'], [14, 16, '#ff9d2e'], [16, 20, '#ff9d2e'],
  [11, 13, '#4aa3ff'], [13, 15, '#4aa3ff'], [15, 19, '#4aa3ff']];  // the speaker's right side orange, left blue
const KEY = 'cortex_video';

/** "Analyze video": upload a clip, follow the measuring, and read the timeline beside the clip.
 *  Stays alive while other pages are open, so an upload or a running analysis isn't lost. */
@Component({
  selector: 'app-video',
  imports: [NgTemplateOutlet, MovementPanel],
  templateUrl: './video.html',
  styleUrls: ['./video.css', './movement.css'],
})
export class VideoPage {
  private http = inject(HttpClient);
  lang = input.required<Lang>();
  active = input(true);
  aiOff = input(false);
  people = input<{ id: string; name: string }[]>([]);
  filed = output<void>();           // a video joined a profile, perhaps a new person's

  // Who is speaking, chosen by the person uploading: '' not chosen, 'none', 'new', or an ID.
  who = signal('');
  about = signal<Record<string, string>>({});
  keep = signal(true);
  readonly settings = ['podium', 'seated_address', 'interview', 'press_conference', 'debate', 'rally', 'meeting', 'other'];
  readonly permissions = ['public_broadcast', 'consent', 'other_basis'];
  named = computed(() => !!this.who() && this.who() !== 'none' && !!this.about()['setting'] && !!this.about()['permission']
    && (this.who() !== 'new' || !!this.about()['new_name']?.trim()));
  ready = computed(() => this.who() === 'none' || this.named());
  speakerName = computed(() => this.people().find((p) => p.id === this.result()?.speaker)?.name ?? '');
  b = computed(() => LANGS[this.lang()]);
  v = computed(() => this.b().vid);
  mt = computed(() => MOVEMENT_TEXT[this.lang()]);
  player = viewChild<ElementRef<HTMLVideoElement>>('player');
  overlay = viewChild<ElementRef<HTMLCanvasElement>>('overlay');

  name = signal('');
  videoUrl = signal('');            // the clip in this browser; never fetched from the server
  playFail = signal(false);
  uploadPct = signal<number | null>(null);
  job = signal('');                 // the running measurement
  progress = signal<Progress | null>(null);
  doneJob = signal('');             // the finished one, which Karnak's text is asked for
  result = signal<VideoResult | null>(null);
  error = signal('');
  reconnecting = signal(false);

  textJob = signal('');
  textProgress = signal<Progress | null>(null);
  text = signal<VideoText | null>(null);
  textError = signal('');

  now = signal(0);                  // where the clip is, in seconds
  hover = signal<number | null>(null);
  private upload: Subscription | null = null;
  private stopAt: number | null = null;   // where a short replay ends
  drawBody = signal(false);
  drawMsg = signal('');
  private skeleton: Skeleton | null = null;

  busy = computed(() => this.uploadPct() !== null || !!this.job());
  readonly rowH = ROW_H;

  constructor() {
    this.restore();
    effect(() => {
      const state = { name: this.name(), job: this.job(), doneJob: this.doneJob(), result: this.result(),
        textJob: this.textJob(), text: this.text() };
      try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch { /* storage full or off */ }
    });
    effect(() => { if (!this.active()) this.player()?.nativeElement.pause(); });
    effect(() => { this.now(); this.drawBody(); this.overlay(); this.paint(); });
  }

  private restore() {
    let st: any = null;
    try { st = JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch { /* nothing usable */ }
    if (!st) return;
    this.name.set(st.name ?? ''); this.doneJob.set(st.doneJob ?? '');
    this.result.set(st.result ?? null); this.text.set(st.text ?? null);
    if (st.result?.speaker && st.result.video_id) this.fetchSaved(st.result.video_id, false);  // the clip, if it was kept
    if (st.job) { this.job.set(st.job); this.pollVideo(st.job, 300); }
    if (st.textJob) { this.textJob.set(st.textJob); this.pollText(st.textJob, 300); }
  }

  // --- Upload and measuring -----------------------------------------------
  choose(event: Event) {
    const file = this.fileOf(event);
    if (!file || this.busy() || !this.ready()) return;
    this.error.set('');
    const ext = file.name.split('.').pop()?.toLowerCase() ?? '';
    if (!TYPES.includes(ext)) { this.error.set(this.v()['err_video-type']); return; }
    if (file.size > MAX_BYTES) { this.error.set(this.v()['err_video-too-big']); return; }
    this.result.set(null); this.doneJob.set(''); this.dropText();
    this.skeleton = null; this.drawBody.set(false); this.drawMsg.set('');
    this.name.set(file.name); this.show(file);
    this.uploadPct.set(0);
    this.upload = this.http.post<{ job: string }>(`${API}/video`, file, {
      params: { filename: file.name, ...this.aboutParams(), keep: this.keep() }, headers: { 'Content-Type': 'application/octet-stream' },
      reportProgress: true, observe: 'events',
    }).subscribe({
      next: (e) => {
        if (e.type === HttpEventType.UploadProgress) {
          this.uploadPct.set(Math.round(100 * e.loaded / (e.total || file.size || 1)));
        } else if (e.type === HttpEventType.Response && e.body) {
          this.uploadPct.set(null); this.progress.set(null);
          this.job.set(e.body.job); this.pollVideo(e.body.job, 1000);
        }
      },
      error: (e) => { this.uploadPct.set(null); this.error.set(this.msg(e?.status, e?.error?.detail)); },
    });
  }

  setAbout(key: string, e: Event) { const v = (e.target as HTMLInputElement).value; this.about.update((a) => ({ ...a, [key]: v })); }
  private aboutParams(): Record<string, string> {
    if (this.who() === 'none' || !this.who()) return {};
    const { new_name, role, ...rest } = this.about();
    const filled = Object.fromEntries(Object.entries(rest).filter(([, v]) => v));
    return { ...filled, language: this.lang(), ...(this.who() === 'new' ? { new_name: new_name.trim(), role: role ?? '' } : { speaker: this.who() }) };
  }

  /** From a profile: ready to add a video of this person. */
  startFor(id: string) { if (!this.busy()) { this.who.set(id); this.about.set({}); this.error.set(''); } }

  /** A finished analysis that isn't in anyone's profile yet. */
  addToProfile() {
    const from = this.doneJob();
    this.error.set('');
    this.http.post<{ speaker: string }>(`${API}/video/${from}/profile`, this.aboutParams(), { params: { title: this.name() } }).subscribe({
      next: ({ speaker }) => { if (from === this.doneJob()) this.result.update((r) => r && { ...r, speaker }); this.filed.emit(); },
      error: (e) => this.error.set(this.msg(e?.status, e?.error?.detail)) });
  }

  /** From a profile: show a video on file without measuring it again. */
  openSaved(id: string) {
    if (this.busy()) return;
    this.dropText(); this.error.set(''); this.skeleton = null; this.drawBody.set(false); this.drawMsg.set('');
    this.result.set(null); this.doneJob.set(''); this.setClip(''); this.name.set('');
    this.fetchSaved(id, true);
  }
  private fetchSaved(id: string, whole: boolean) {
    this.http.get<{ title: string; result: VideoResult; clip: string | null }>(`${API}/videos/${id}`).subscribe({
      next: (v) => {
        if (whole) { this.name.set(v.title); this.result.set(v.result); this.doneJob.set(id); }
        else if (this.result()?.video_id !== id || this.videoUrl()) return;
        if (v.clip) this.setClip(API + v.clip);
      },
      error: (e) => { if (whole) this.error.set(this.msg(e?.status, e?.error?.detail)); } });
  }

  /** After a refresh the browser no longer has the clip: pick it again just to watch it. */
  reopen(event: Event) {
    const file = this.fileOf(event);
    if (file) this.show(file);
  }

  private fileOf(event: Event): File | undefined {
    const box = event.target as HTMLInputElement;
    const file = box.files?.[0];
    box.value = '';
    return file;
  }

  private show(file: File) { this.setClip(URL.createObjectURL(file)); }
  private setClip(url: string) {
    if (this.videoUrl().startsWith('blob:')) URL.revokeObjectURL(this.videoUrl());
    this.videoUrl.set(url);
    this.playFail.set(false); this.now.set(0);
  }

  stop() {
    this.upload?.unsubscribe(); this.upload = null; this.uploadPct.set(null);
    const id = this.job();
    this.job.set(''); this.progress.set(null); this.reconnecting.set(false);
    if (id) this.http.delete(`${API}/jobs/${id}`).subscribe({ error: () => {} });
  }

  private pollVideo(id: string, wait = 1500) {
    this.poll<VideoResult>(id, wait, () => this.job() === id, (p) => this.progress.set(p), (j) => {
      this.job.set(''); this.progress.set(null);
      if (j.status === 'done' && j.result) {
        this.result.set(j.result); this.doneJob.set(id);
        if (j.result.speaker) this.filed.emit();
        if (!this.aiOff()) this.write();
      } else if (j.status !== 'stopped') this.error.set(this.msg(j.code, j.error));
    });
  }

  // --- Karnak's description -----------------------------------------------
  private dropText() {
    const id = this.textJob();
    this.textJob.set(''); this.text.set(null); this.textError.set(''); this.textProgress.set(null);
    if (id) this.http.delete(`${API}/jobs/${id}`).subscribe({ error: () => {} });
  }

  write() {
    const from = this.doneJob();
    if (!from) return;
    this.dropText();
    this.http.post<{ job: string }>(`${API}/video/${from}/text`, { language: this.lang() }).subscribe({
      next: ({ job }) => { if (this.doneJob() === from) { this.textJob.set(job); this.pollText(job); } },
      error: (e) => this.textError.set(this.msg(e?.status, e?.error?.detail)),
    });
  }

  stopText() { this.dropText(); this.textError.set(this.v()['textStopped']); }

  private pollText(id: string, wait = 2000) {
    this.poll<VideoText>(id, wait, () => this.textJob() === id, (p) => this.textProgress.set(p), (j) => {
      this.textJob.set(''); this.textProgress.set(null);
      if (j.status === 'done' && j.result) this.text.set(j.result);
      else this.textError.set(j.status === 'stopped' ? this.v()['textStopped']
        : j.code === 503 ? this.v()['textOff'] : this.v()['textFailed']);
    });
  }

  /** Ask about a server job until it ends; keep asking while the server is out of reach. */
  private poll<T>(id: string, wait: number, current: () => boolean, tick: (p: Progress | null) => void,
                  end: (j: Job<T>) => void) {
    setTimeout(() => {
      if (!current()) return;
      this.http.get<Job<T>>(`${API}/jobs/${id}`).subscribe({
        next: (j) => {
          if (!current()) return;
          this.reconnecting.set(false);
          if (j.status === 'running') { tick(j.progress); this.poll(id, 1500, current, tick, end); }
          else end(j);
        },
        error: (e) => {
          if (!current()) return;
          const retry = [0, 502, 503, 504].includes(e?.status);
          this.reconnecting.set(retry);
          if (retry) this.poll(id, Math.min(20000, Math.max(3000, wait * 1.5)), current, tick, end);
          else end({ status: 'failed', result: null, error: e?.error?.detail ?? '', code: e?.status ?? 0, progress: null });
        },
      });
    }, wait);
  }

  private msg(status: number, detail: unknown): string {
    const v = this.v();
    if (status === 0) return this.b().errReach.replace('{api}', API);
    if (typeof detail === 'string' && v['err_' + detail]) return v['err_' + detail];
    if (status === 404) return v['err_video-gone'];
    if (status === 413) return v['err_video-too-big'];
    return (typeof detail === 'string' && v['err_' + detail]) || v['err_other'];
  }

  // --- The clip and the timeline ------------------------------------------
  onTime(e: Event) {
    const el = e.target as HTMLVideoElement;
    this.now.set(el.currentTime);
    if (this.stopAt !== null && el.currentTime >= this.stopAt) { this.stopAt = null; el.pause(); }
  }

  /** Show one movement and stop after it. */
  replay(p: { from: number; to: number }) { this.seek(p.from, true); this.stopAt = p.to; }

  // The tracked points over the picture, so a person can see whether the tracking is right.
  toggleBody(e: Event) {
    const on = (e.target as HTMLInputElement).checked;
    this.drawMsg.set('');
    if (!on || this.skeleton) { this.drawBody.set(on); return; }
    const from = this.doneJob();
    this.http.get<Skeleton>(`${API}/video/${from}/skeleton`).subscribe({
      next: (s) => { if (from === this.doneJob()) { this.skeleton = s; this.drawBody.set(true); this.follow(); } },
      error: () => { this.drawMsg.set(this.mt()['rawGone']); (e.target as HTMLInputElement).checked = false; } });
  }
  /** Redraw with every picture while the clip plays; "timeupdate" alone comes only 4 times a second. */
  follow() {
    const el = this.player()?.nativeElement;
    if (!this.drawBody() || !el || el.paused) return;
    this.paint(); requestAnimationFrame(() => this.follow());
  }
  private paint() {
    const c = this.overlay()?.nativeElement, el = this.player()?.nativeElement, s = this.skeleton;
    if (!c || !el) return;
    const w = c.width = el.clientWidth, h = c.height = el.clientHeight, g = c.getContext('2d');
    if (!g || !s || !this.drawBody() || !el.videoWidth) return;
    const t = el.currentTime;
    let a = 0, b = s.t.length;                        // last frame at or before now
    while (b - a > 1) { const m = (a + b) >> 1; if (s.t[m] <= t + 0.02) a = m; else b = m; }
    const f = s.frames[a];
    if (!f || Math.abs(s.t[a] - t) > 0.25) return;
    const k = Math.min(w / el.videoWidth, h / el.videoHeight);  // the picture may have bars around it
    const ox = (w - k * el.videoWidth) / 2, oy = (h - k * el.videoHeight) / 2;
    const at = (id: number) => { const p = f[s.points.indexOf(id)]; return p && [ox + p[0] * k * el.videoWidth, oy + p[1] * k * el.videoHeight]; };
    g.lineWidth = 3; g.lineCap = 'round';
    for (const [i, j, color] of BONES) {
      const p = at(i), q = at(j);
      if (p && q) { g.strokeStyle = color; g.beginPath(); g.moveTo(p[0], p[1]); g.lineTo(q[0], q[1]); g.stroke(); }
    }
  }

  seek(t: number, play = false) {
    this.stopAt = null;
    const max = this.result()?.duration ?? 0;
    t = Math.max(0, Math.min(max, t));
    this.now.set(t);
    const el = this.player()?.nativeElement;
    if (el && !this.playFail()) { el.currentTime = t; if (play) el.play().catch(() => {}); }
  }

  private timeAt(e: MouseEvent): number {
    const box = (e.currentTarget as HTMLElement).getBoundingClientRect();
    return Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)) * (this.result()?.duration ?? 0);
  }
  onHover(e: MouseEvent) { this.hover.set(this.timeAt(e)); }
  onPick(e: MouseEvent) { this.seek(this.timeAt(e)); }
  onKey(e: KeyboardEvent) {
    const max = this.result()?.duration ?? 0;
    const to: Record<string, number> = { ArrowRight: this.now() + 1, ArrowLeft: this.now() - 1,
      PageDown: this.now() + 10, PageUp: this.now() - 10, Home: 0, End: max };
    if (!(e.key in to)) return;
    e.preventDefault(); this.seek(to[e.key]);
  }

  /** Where the figures at the end of each row are read: under the pointer, or where the clip is. */
  at = computed(() => this.hover() ?? this.now());
  pos(t: number): number { return 100 * Math.min(1, t / (this.result()?.duration || 1)); }

  groups = computed(() => {
    const r = this.result();
    if (!r) return [];
    return Object.entries(GROUPS).map(([key, names]) => ({ key,
      rows: names.filter((n) => r.measures[n]?.usual != null).map((n) => this.row(r, n)) })).filter((g) => g.rows.length);
  });
  unseen = computed(() => {
    const r = this.result();
    return r ? Object.values(GROUPS).flat().filter((n) => r.measures[n]?.usual == null) : [];
  });

  private row(r: VideoResult, key: string): Row {
    const m = r.measures[key], usual = m.usual!;
    const d = r.lines[key].map((x) => (x == null ? null : x - usual));
    const seen = d.filter((x): x is number => x != null);
    // Never zoom in past what would count as a notable change, or noise looks dramatic.
    const top = Math.max(m.least * 1.3, ...seen), low = Math.min(-m.least * 0.6, ...seen);
    const y = (x: number) => 2 + (ROW_H - 4) * (top - x) / (top - low);
    const n = d.length;
    let line = '', pen = false;
    d.forEach((x, i) => {
      if (x == null) { pen = false; return; }
      const at = `${(1000 * (i + 0.5) / n).toFixed(1)} ${y(x).toFixed(1)}`;
      line += pen ? `L${at}` : `M${at}`;
      if (!pen && (i + 1 >= n || d[i + 1] == null)) line += `h${(400 / n).toFixed(1)}`;  // one lone point
      pen = true;
    });
    return { key, unit: m.unit, line, zero: y(0), bands: r.moments.filter((x) => x.measure === key).map((x) => ({
      x: 1000 * x.start / r.duration, w: Math.max(4, 1000 * (x.end - x.start) / r.duration) })) };
  }

  valueAt(key: string): string {
    const r = this.result();
    if (!r) return '';
    const line = r.lines[key], x = line[Math.min(line.length - 1, Math.floor(this.at() / r.step))];
    return x == null ? '–' : this.change(key, x - r.measures[key].usual!);
  }

  /** "+12", "−3°": a change from the usual level, short. */
  change(key: string, d: number | null | undefined): string {
    if (d == null) return '–';
    const unit = this.result()?.measures[key]?.unit ?? '';
    const digits = unit === 'sw/s' ? 1 : 0;
    const size = Math.abs(d).toFixed(digits);
    const sign = Number(size) === 0 ? '' : d > 0 ? '+' : '−';
    return sign + size + (unit === 'deg' ? '°' : unit === '%' ? '%' : '');
  }
  third(key: string, k: number): string {
    const m = this.result()!.measures[key], x = m.thirds[k];
    return x == null || m.usual == null ? '–' : this.change(key, x - m.usual);
  }
  allRows = computed(() => Object.values(GROUPS).flat().filter((n) => this.result()?.measures[n]));

  inMoment(m: Moment): boolean { return this.now() >= m.start - 0.3 && this.now() <= m.end + 0.3; }
  ticks = computed(() => {
    const d = this.result()?.duration ?? 0;
    const step = [5, 10, 15, 30, 60, 120, 300, 600, 900].find((s) => d / s <= 7) ?? 900;
    const out: number[] = [];
    for (let t = 0; t <= d - step * 0.4; t += step) out.push(t);
    return out;
  });

  clock(t: number): string { return `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`; }
  pct(x: number): string { return Math.round(100 * x) + '%'; }
  left(p: Progress | null): string {
    const s = p?.eta_seconds, m = this.b().meter;
    return s == null ? '' : s < 60 ? m['lessMin'] : m['mins'].replace('{n}', String(Math.round(s / 60)));
  }
}
