// Run after npm run build with Playwright available on NODE_PATH.
// No production services, user profile, network or real downloads are needed.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const { join } = require('node:path')
const dist = join(__dirname, '../web_frontend/dist')
;(async () => {
  const b = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || '/usr/bin/chromium',
    headless: true,
  })
  try {
    for (const [width, theme, oled] of [
      [390, 'dark', true],
      [390, 'light', false],
      [1280, 'dark', false],
    ]) {
      const p = await b.newPage({ viewport: { width, height: 844 } })
      p.setDefaultTimeout(2600)
      const errors = []
      p.on('pageerror', (e) => errors.push(e.message))
      const result = []
      const cards = [
        {
          id: 'low',
          kind: 'video',
          status: 'ready',
          url: 'https://www.youtube.com/watch?v=mock',
          video: {
            platform: 'YouTube',
            title: 'video',
            options: [
              {
                index: 0,
                height: 480,
                width: 854,
                pixel_height: 480,
                vbr: 1224,
                codec: 'H.264',
                kind: 'video',
                stream_mode: 'single',
                label: '480p',
              },
            ],
          },
        },
      ]
      const items = [1, 2].map((id) => ({
        id,
        exists: true,
        filepath: '/downloads/test' + id + '.mp4',
        title: 'test' + id,
        url: 'https://site.invalid',
      }))
      await p.route('**/*', async (r) => {
        const u = new URL(r.request().url()),
          path = u.pathname
        if (path == '/' || path.startsWith('/assets/'))
          return r.fulfill({ path: dist + (path === '/' ? '/index.html' : path) })
        if (r.request().method() === 'POST') result.push([path, r.request().postDataJSON()])
        const obj =
          {
            '/api/auth/me': { username: 'mock' },
            '/api/bootstrap': { settings: { theme, dark_oled: oled }, cards },
            '/api/history': { items },
            '/api/integrations/history': [],
            '/api/integrations/jobs': [],
            '/api/integrations/config': {},
            '/api/integrations/media/check': { compatible: false },
            '/api/integrations/media/jobs': [],
            '/api/integrations/nodes': {
              processors: [{ name: 'mock', id: 1, presets_json: ['demo'], enabled: true }],
              downloaders: [{ id: 1, name: 'qb', type: 'qbittorrent', enabled: true, is_default_bt: true }],
              delegated_tasks: [],
            },
            '/api/integrations/postprocess': { rules: [], max_concurrency: 1 },
          }[path] || {}
        return r.fulfill({ json: obj })
      })
      const click = async (name) => p.getByText(name, { exact: true }).first().click()
      const menu = async () => {
        if (width === 390) await p.getByLabel('打开菜单').click()
      }
      const check = async (sel) => {
        const w = await p
          .locator(sel)
          .first()
          .evaluate((x) => [x.scrollWidth, x.clientWidth])
        assert.ok(w[0] <= w[1] + 1, sel + ' overflow ' + w)
      }
      await p.goto('http://mock.invalid')
      await p.getByText(/最高仅 480p/).waitFor()
      await check('.main-scroll')
      await click('磁力 / 种子委托')
      await check('.modal-card')
      await p.getByPlaceholder('magnet: 或 .torrent 链接').fill('magnet:?xt=urn:btih:dummy')
      await click('提交委托')
      await menu()
      await click('媒体库')
      for (const i of [1, 2]) await p.getByLabel('选择 test' + i).click()
      await click('合并视频')
      await check('.tool')
      await p.locator('.clip').last().dragTo(p.locator('.clip').first())
      await p.getByLabel(/规格不一致/).check()
      await click('开始处理')
      await p.getByText('暂无后处理任务').waitFor()
      await p.locator('.tool .icon-only').click()
      await p.getByLabel('选择 test1').click()
      await click('快速裁剪')
      await check('.tool')
      await p.locator('.tool .icon-only').click()
      await menu()
      await click('设置')
      await click('开放联动')
      for (const s of ['外部处理器', '外部下载器', '后处理规则']) {
        await click(s)
        await p.getByText('新增' + s, { exact: true }).waitFor()
        await check('.node')
      }
      const merge = result.find((x) => x[0].endsWith('/merge'))[1]
      assert.deepEqual(merge.input_ids, [2, 1])
      assert.equal(merge.reencode, true)
      assert.equal(merge.delete_sources, false)
      assert.equal(merge.auto_archive, true)
      assert.equal(result.find((x) => x[0].endsWith('/delegate'))[1].downloader_id, 1)
      assert.deepEqual(errors, [])
      console.log('OK', width, theme, oled ? 'OLED' : '')
      await p.close()
    }
  } finally {
    await b.close()
  }
})()
