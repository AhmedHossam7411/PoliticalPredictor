import { Component, computed, effect, inject, input, output, signal, untracked } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { API } from './api-url';
import { Lang } from './i18n';
import { MOVEMENT_TEXT } from './movement-text';

interface OnFile { video_id: string; title: string; added: string; recording: Record<string, string>; duration: number;
  profile: Record<string, any>; events: number; checked: number; clip: boolean; }
interface Portfolio { videos: OnFile[]; needed: number;
  usual: Record<string, { videos: number; figures: Record<string, { mean: number; n: number }> }>; }

/** The videos on file for one stakeholder, shown in their profile. */
@Component({
  selector: 'app-person-videos',
  styleUrls: ['./video.css', './movement.css'],
  template: `
    <h3>{{ t()['pv_title'] }}</h3>
    @if (data(); as d) {
      @if (d.videos.length) {
        <div class="scroll"><table>
          <thead><tr><th>{{ t()['pv_video'] }}</th><th>{{ t()['setting'] }}</th><th>{{ t()['p_gpm'] }}</th><th>{{ t()['pv_checked'] }}</th><th></th></tr></thead>
          <tbody>@for (v of d.videos; track v.video_id) {
            <tr><td><strong dir="auto">{{ v.title }}</strong><small><span dir="ltr">{{ v.recording['date'] || v.added }} · {{ clock(v.duration) }}</span>
                @if (!v.clip) { · {{ t()['pv_noClip'] }} }</small></td>
              <td>{{ v.recording['setting'] ? t()['setting_' + v.recording['setting']] : '–' }}</td>
              <td>{{ v.profile['gpm'] ?? t()['notSeen'] }}</td><td dir="ltr" class="start">{{ v.checked }} / {{ v.events }}</td>
              <td><button class="ghost small" (click)="open.emit(v.video_id)">{{ t()['pv_open'] }}</button>
                <button class="ghost small" (click)="remove(v)" [attr.aria-label]="t()['pv_remove'] + ': ' + v.title">{{ t()['pv_remove'] }}</button></td></tr>
          }</tbody></table></div>
        @for (u of usual(); track u.setting) {
          <p><strong>{{ t()['pv_usual'] }} · {{ t()['setting_' + u.setting] }}:</strong>
            @if (u.videos >= d.needed) {
              @for (f of u.figures; track f.key) { <span class="chip">{{ t()['p_' + f.key] }}: {{ f.text }}</span> }
            } @else { <span class="soft">{{ t()['pv_more'].replace('{n}', '' + u.videos).replace('{m}', '' + d.needed) }}</span> }</p>
        }
        <p class="note">{{ t()['pv_note'] }}</p>
      } @else { <p class="note">{{ t()['pv_none'] }}</p> }
    }
    @if (failed()) { <p class="error" role="alert">{{ t()['pv_failed'] }}</p> }
    <button class="ghost small" (click)="add.emit()">+ {{ t()['pv_add'] }}</button>`,
})
export class PersonVideos {
  private http = inject(HttpClient);
  sid = input.required<string>();
  lang = input.required<Lang>();
  open = output<string>();
  add = output<void>();
  t = computed(() => MOVEMENT_TEXT[this.lang()]);
  data = signal<Portfolio | null>(null);
  failed = signal(false);

  constructor() { effect(() => { const s = this.sid(); untracked(() => this.load(s)); }); }

  private load(sid: string) {
    this.data.set(null); this.failed.set(false);
    this.http.get<Portfolio>(`${API}/stakeholders/${encodeURIComponent(sid)}/videos`).subscribe({
      next: (d) => { if (sid === this.sid()) this.data.set(d); }, error: () => this.failed.set(true) });
  }
  usual = computed(() => Object.entries(this.data()?.usual ?? {}).map(([setting, u]) => ({ setting, videos: u.videos,
    figures: Object.entries(u.figures).map(([key, f]) => ({ key, text: key === 'bilateral' ? Math.round(100 * f.mean) + '%' : f.mean.toFixed(1) })) })));
  remove(v: OnFile) {
    if (!window.confirm(this.t()['pv_confirm'].replace('{name}', v.title))) return;
    this.http.delete(`${API}/videos/${v.video_id}`).subscribe({ next: () => this.load(this.sid()), error: () => this.failed.set(true) });
  }
  clock(t: number): string { return `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`; }
}
