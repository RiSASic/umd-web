import type { ParsedVideo, QualityOption } from '../../api'
import { store } from '../../store'

export function badges(o?: QualityOption) {
  if (!o || !['video', 'image'].includes(o.kind)) return []
  const size =
    o.width && o.pixel_height ? o.width + '×' + o.pixel_height : o.height ? o.height + 'p' : '尺寸未知'
  if (o.kind === 'image') return [size, o.original == null ? '原图未确认' : o.original ? '原图' : '非原图']
  return [
    size,
    o.codec,
    o.vbr ? Math.round(o.vbr) + ' kbps' : '',
    o.stream_mode === 'mux' ? '音视频分离混流' : o.stream_mode === 'single' ? '单流' : '',
  ].filter(Boolean)
}

export function diagnosis(v: ParsedVideo, site: string) {
  const choices = v.options.filter((o) => o.kind === 'video')
  const warnings = []
  if (choices.length && choices.every((o) => o.height > 0 && o.height <= 480))
    warnings.push('最高仅 ' + Math.max(...choices.map((o) => o.height)) + 'p，可能受片源或账号权限限制')
  if (choices.length && choices.every((o) => o.stream_mode === 'single'))
    warnings.push('仅返回单流，未提供分离音视频格式')
  const auth = {
    bilibili: ['B 站', v.bili_cookie || store.cookies.some((n) => /^(site_)?bilibili(\.com)?$/.test(n))],
    youtube: ['YouTube', store.cookies.some((n) => /^(site_)?youtube(\.com)?$/.test(n))],
    x: ['X', store.cookies.some((n) => /^(site_)?(twitter|x)(\.com)?$/.test(n))],
  }[site]
  if (auth && !auth[1]) warnings.push('未配置 ' + auth[0] + ' Cookie，画质可能受限')
  return warnings.join('。')
}
