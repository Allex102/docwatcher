import { test, expect, type Page } from '@playwright/test'

async function fits(page: Page) {
  expect(
    await page.evaluate(() =>
      [document.documentElement, ...document.querySelectorAll('main')].every(
        (e) => e.scrollWidth <= e.clientWidth + 1,
      ),
    ),
  ).toBe(true)
}
test('registration, new version, access settings, refresh and logout', async ({ page }) => {
  test.skip(!process.env.LIVE_API, 'Requires an isolated test API and creates a tenant')
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto('/')
  await page.getByText('Регистрация').click()
  await page.getByLabel('Организация').fill('Browser test')
  await page.getByLabel('Электронная почта').fill('qa' + Date.now() + '@example.org')
  await page.getByLabel('Пароль').fill('Only-for-tests-123!')
  await page.getByText('Создать организацию').click()
  await expect(page.getByText('Что хотите узнать из документов?')).toBeVisible()
  // The tenant is empty. The real API can stream an abstention without a model.
  await page.getByLabel('Вопрос', { exact: true }).fill('Нет источников?')
  const response = page.waitForResponse((r) => r.url().endsWith('/chat/completions'))
  await page.getByLabel('Отправить').click()
  expect((await response).headers()['content-type']).toContain('application/x-ndjson')
  await expect(page.getByText(/Подходящих фрагментов не найдено/)).toBeVisible()
  await page.getByRole('link', { name: 'История' }).click()
  await page.getByRole('button', { name: /Нет источников/ }).click()
  await page.getByText('Продолжить диалог').click()
  await expect(page.locator('.turn .bubble')).toHaveText('Нет источников?')
  await page.getByRole('button', { name: 'Новый диалог' }).click()
  await expect(page.locator('.turn')).toHaveCount(0)
  await page.getByRole('link', { name: 'Документы' }).click()
  const upload = async (text: string) =>
    page
      .locator('input[type=file]')
      .setInputFiles({ name: 'rules.txt', mimeType: 'text/plain', buffer: Buffer.from(text) })
  await upload('Первый текст')
  await expect(page.locator('pre')).toHaveText('Первый текст')
  await upload('Новый текст')
  await expect(page.locator('pre')).toHaveText('Новый текст')
  await page.reload()
  await expect(page.locator('pre')).toHaveText('Новый текст')
  await page.getByRole('button', { name: 'Доступ', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText('Чтение')
  await page.keyboard.press('Escape')
  await page.getByLabel('Сравнить с версией').selectOption('1')
  await expect(page.getByText('Сравнение версий 1 и 2')).toBeVisible()
  await page.getByRole('link', { name: 'Документы', exact: true }).first().click()
  await page.getByTitle('В избранное').click()
  await expect(page.getByTitle('Убрать из избранного')).toBeVisible()
  await page.getByRole('button', { name: 'Избранное', exact: true }).click()
  await page.getByTitle('Новая папка').click()
  await page.getByLabel('Название папки').fill('Работа')
  await page.getByRole('button', { name: 'Создать', exact: true }).click()
  await expect(page.getByText('Записей пока нет')).toBeVisible()
  await page.getByLabel('Личная папка').selectOption('')
  await page.getByTitle('Переместить в папку').click()
  await page.getByLabel('Папка назначения').selectOption({ label: 'Работа' })
  await page.getByText('Сохранить', { exact: true }).click()
  await expect(page.locator('.folder-tag')).toHaveText('Работа')
  await page.getByLabel('Личная папка').selectOption({ label: 'Работа' })
  await page.getByLabel('Поиск по названию').fill('rules')
  await expect(page.getByRole('link', { name: /rules.txt/ })).toBeVisible()
  await page.setViewportSize({ width: 375, height: 790 })
  await fits(page)
  page.once('dialog', (d) => d.accept())
  await page.getByTitle('Удалить папку').click()
  await expect(page.locator('.folder-tag')).toHaveCount(0)
  await expect(page.getByTitle('Убрать из избранного')).toBeVisible()
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.getByRole('link', { name: 'Управление' }).click()
  await expect(page.getByText('Владелец').last()).toBeVisible()
  await page.getByRole('button', { name: 'Группы' }).click()
  await page.getByPlaceholder('Название группы').fill('Тест')
  await page.getByText('Создать', { exact: true }).click()
  await expect(page.getByText('Состав')).toBeVisible()
  await page.getByTitle('Настройки').click()
  await page.getByText('Выйти').click()
  await expect(page.getByText('Войти')).toBeVisible()
  expect(errors).toEqual([])
})

test('viewer opens exact second citation on mobile and desktop', async ({ page, browser }) => {
  const blank = await browser.newPage()
  await blank.setContent('<h1>Page 1</h1><h1 style="break-before:page">Page 2</h1>')
  const pdf = await blank.pdf()
  await blank.close()
  const calls: string[] = []
  await page.route('**/api/v1/**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname.slice('/api/v1'.length)
    const source = {
      filename: 'отпуск.pdf',
      document_id: 'doc',
      version: 3,
      quote: '28 дней',
      page_number: 2,
    }
    if (path === '/auth/login')
      return route.fulfill({
        json: { refresh_token: 'refresh', access_token: 'jwt', tenant_id: 'tenant' },
      })
    if (req.headers().authorization !== 'Bearer jwt') return route.fulfill({ status: 401 })
    if (path === '/auth/me')
      return route.fulfill({ json: { role: 'viewer', email: 'alex@example.org', session_id: 's' } })
    if (path === '/chat/completions') {
      const payload = req.postDataJSON()
      if (payload.document_ids) {
        expect(payload.document_ids).toEqual(['doc', 'other'])
        expect(payload.document_id).toBeUndefined()
        expect(payload.reply_to).toBeUndefined()
        return route.fulfill({ json: { answer: 'Сопоставлены два документа.', sources: [] } })
      }
      if (payload.summarize) {
        expect(payload.document_id).toBe('doc')
        expect(payload.reply_to).toBeUndefined()
        return route.fulfill({
          json: {
            answer: 'Общий отказ',
            sources: [],
            insufficient_context: true,
            reason: 'invalid_citation',
            citation_issue: 'quote_not_found',
          },
        })
      }
      calls.push(payload.mode)
      return route.fulfill({
        json: {
          answer: 'Отпуск составляет 28 дней. [2]',
          sources: [{ ...source, version: 1, page_number: 1 }, source],
        },
      })
    }
    if (path === '/documents' && !req.url().includes('folder_id')) {
      const title = new URL(req.url()).searchParams.get('title') ?? ''
      const documents = [
        { id: 'doc', title: 'отпуск.pdf', latest_version: { status: 'indexed' } },
        { id: 'other', title: 'приказ.docx', latest_version: { status: 'indexed' } },
        { id: 'pending', title: 'новый.txt', latest_version: { status: 'processing' } },
      ]
      return route.fulfill({ json: documents.filter((d) => d.title.includes(title)) })
    }
    if (path === '/documents/doc/versions/3/download')
      return route.fulfill({ body: pdf, contentType: 'application/octet-stream' })
    return route.fulfill({ json: [] })
  })
  await page.goto('/')
  await page.getByLabel('ID организации').fill('b7af43ee-4fee-4ceb-b0e6-536b19218e17')
  await page.getByLabel('Электронная почта').fill('alex@example.org')
  await page.getByLabel('Пароль').fill('Only-for-tests-123!')
  await page.getByText('Войти').click()
  await expect(page.getByText('Привет, alex!')).toBeVisible()
  await expect(page.getByText('Управление')).toHaveCount(0)
  await fits(page)
  await page.getByTitle('Тёмная тема').click()
  await page.setViewportSize({ width: 375, height: 790 })
  await fits(page)
  await page.getByText('Составить список').click()
  await expect(page.getByLabel('Вопрос', { exact: true })).toHaveValue(/в документе\.$/)
  await page.getByText('Найти различия').click()
  const picker = page.getByRole('dialog')
  await expect(picker.getByText('Загрузить с устройства')).toHaveCount(0)
  const done = picker.getByRole('button', { name: 'Готово' })
  await expect(picker.getByRole('checkbox', { name: /новый/ })).toBeDisabled()
  await picker.getByRole('checkbox', { name: 'отпуск.pdf' }).check()
  await expect(done).toBeDisabled()
  await picker.getByRole('searchbox').fill('приказ')
  await expect(picker.getByRole('checkbox')).toHaveCount(1)
  await picker.getByRole('checkbox', { name: 'приказ.docx' }).check()
  await done.click()
  await fits(page)
  await page.getByLabel('Отправить').click()
  await expect(page.getByText('Сопоставлены два документа.')).toBeVisible()
  await page.getByRole('button', { name: 'Прикрепить документы' }).click()
  await picker.getByRole('checkbox', { name: 'отпуск.pdf' }).uncheck()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'Открепить отпуск.pdf' })).toBeVisible()
  await page.getByRole('button', { name: 'Открепить приказ.docx' }).click()
  await page.getByText('Сделать выжимку').click()
  await expect(page.getByLabel('Режим ответа')).toHaveValue('summary')
  await page.getByLabel('Отправить').click()
  await expect(page.getByText(/Цитата модели не найдена/)).toBeVisible()
  await expect(page.getByText('Общий отказ')).toHaveCount(0)
  await fits(page)
  await page.getByLabel('Режим ответа').selectOption('advanced')
  await page.getByLabel('Вопрос', { exact: true }).fill('Сколько дней?')
  await page.getByLabel('Отправить').click()
  await page.getByRole('button', { name: '[2]', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText('Версия 3')
  await expect(page.locator('canvas')).toHaveAttribute('aria-label', 'Страница 2')
  await expect(page.locator('canvas')).not.toHaveAttribute('width', '300')
  expect(calls).toEqual(['hybrid'])
  await page.keyboard.press('Escape')
  await page.getByTitle('Меню').click()
  await page.getByRole('link', { name: 'Документы' }).click()
  await expect(page.getByText('Доступные для чтения файлы')).toBeVisible()
  await expect(page.getByText('Загрузить')).toHaveCount(0)
  await fits(page)
})

test('invited reader can open a shared file until access is revoked', async ({ page, browser }) => {
  test.skip(!process.env.LIVE_API, 'Requires an isolated test API and creates two users')
  const email = 'viewer' + Date.now() + '@example.org'
  await page.goto('/')
  await page.getByText('Регистрация').click()
  await page.getByLabel('Организация').fill('ACL test')
  await page.getByLabel('Электронная почта').fill('owner' + Date.now() + '@example.org')
  await page.getByLabel('Пароль').fill('Only-for-tests-123!')
  await page.getByText('Создать организацию').click()
  await page.getByRole('link', { name: 'Управление' }).click()
  await page.getByRole('button', { name: 'Приглашения' }).click()
  await page.getByPlaceholder('Электронная почта').fill(email)
  await page.getByText('Пригласить', { exact: true }).click()
  const token = await page.locator('dialog code').innerText()
  await page.keyboard.press('Escape')
  const guest = await browser.newPage()
  await guest.goto(page.url().split('/admin')[0])
  await guest.getByText('У меня есть приглашение').click()
  await guest.getByLabel('Код приглашения').fill(token)
  await guest.getByLabel('Пароль').fill('Only-for-tests-123!')
  await guest.getByText('Присоединиться').click()
  await expect(guest.getByText('Что хотите узнать из документов?')).toBeVisible()
  await expect(guest.getByRole('link', { name: 'Управление' })).toHaveCount(0)
  await page.getByRole('link', { name: 'Документы' }).click()
  await page.locator('input[type=file]').setInputFiles({
    name: 'shared.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('Общий документ'),
  })
  await expect(page.locator('pre')).toHaveText('Общий документ')
  await page.getByRole('button', { name: 'Доступ', exact: true }).click()
  await page.getByLabel('Участник').selectOption({ label: email })
  page.once('dialog', (d) => d.accept())
  await page.getByText('Предоставить доступ').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button', { name: 'Доступ', exact: true }).click()
  await expect(page.getByRole('group', { name: email, exact: true })).toBeVisible()
  await expect(page.getByText('Отозвать', { exact: true })).toBeVisible()
  await guest.goto(page.url())
  await expect(guest.locator('pre')).toHaveText('Общий документ')
  await expect(guest.getByRole('button', { name: 'Новая версия' })).toHaveCount(0)
  page.once('dialog', (d) => d.accept())
  await page.getByText('Отозвать', { exact: true }).click()
  await expect(page.getByText('Отозвать', { exact: true })).toHaveCount(0)
  await guest.reload()
  await expect(guest.getByRole('alert')).toContainText('доступ отозван')
  await expect(guest.locator('pre')).toHaveCount(0)
  await guest.close()
})

test('indexed document, verified streamed citations and a follow-up with real models', async ({
  page,
}) => {
  test.skip(!process.env.LIVE_RAG, 'Requires an isolated full RAG stack including llama.cpp')
  test.setTimeout(420000)
  await page.goto('/')
  await page.getByText('Регистрация').click()
  await page.getByLabel('Организация').fill('Browser RAG')
  await page.getByLabel('Электронная почта').fill('rag' + Date.now() + '@example.org')
  await page.getByLabel('Пароль').fill('Only-for-tests-123!')
  await page.getByText('Создать организацию').click()
  await page.getByRole('link', { name: 'Документы' }).click()
  await page.locator('input[type=file]').setInputFiles({
    name: 'policy.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(
      'В компании Альтаир ежегодный оплачиваемый отпуск составляет 37 календарных дней. Заявление на этот отпуск необходимо подать за 12 дней до его начала.',
    ),
  })
  await expect(page.locator('.status.indexed')).toBeVisible({ timeout: 150000 })
  let parent: string | undefined
  for (const [question, expected] of [
    ['Сколько календарных дней составляет ежегодный оплачиваемый отпуск в компании Альтаир?', '37'],
    ['За сколько дней до его начала нужно подать заявление?', '12'],
  ]) {
    await page.getByLabel('Вопрос', { exact: true }).fill(question)
    const pending = page.waitForResponse((r) => r.url().endsWith('/chat/completions'), {
      timeout: 120000,
    })
    await page.getByLabel('Отправить').click()
    const res = await pending
    expect(res.request().postDataJSON().reply_to).toEqual(parent)
    const events = (await res.text())
      .trim()
      .split('\n')
      .map((line) => JSON.parse(line))
    expect(events.some((e) => e.stage === 'delta')).toBeTruthy()
    if (parent) expect(events.some((e) => e.stage === 'memory')).toBeTruthy()
    const final = events.at(-1)
    expect(final.type).toBe('answer')
    expect(
      final.response.sources.some((s: { quote: string }) => s.quote.includes(expected)),
    ).toBeTruthy()
    parent = final.turn_id
    await expect(page.locator('.answer .prose').last()).toContainText(expected)
  }
  await page.locator('.answer').last().locator('.cite').first().click()
  await expect(page.getByRole('dialog').locator('blockquote')).toContainText('12')
})

test('chat uploads a batch and waits until all selected files are indexed', async ({ page }) => {
  const uploads: string[] = []
  let indexed = false
  await page.route('**/api/v1/**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname.slice('/api/v1'.length)
    if (path === '/auth/login')
      return route.fulfill({
        json: { refresh_token: 'refresh', access_token: 'jwt', tenant_id: 'tenant' },
      })
    if (path === '/auth/me')
      return route.fulfill({ json: { role: 'owner', email: 'qa@example.org', session_id: 's' } })
    if (path === '/documents' && req.method() === 'POST') {
      const filename =
        req
          .postDataBuffer()
          ?.toString()
          .match(/filename="([^"]+)"/)?.[1] ?? ''
      expect(req.postDataBuffer()?.toString()).toContain('name="organization_read"')
      uploads.push(filename)
      if (filename === 'broken.pdf') return route.fulfill({ status: 415, json: {} })
      return route.fulfill({
        status: 201,
        json: { document_id: filename, filename, status: 'uploaded' },
      })
    }
    if (path.startsWith('/documents/')) {
      return route.fulfill({
        json: { latest_version: { status: indexed ? 'indexed' : 'processing' } },
      })
    }
    if (path === '/chat/completions') {
      expect(req.postDataJSON().document_ids).toEqual(['first.txt', 'second.txt'])
      return route.fulfill({ json: { answer: 'Оба файла обработаны.', sources: [] } })
    }
    return route.fulfill({ json: [] })
  })
  await page.goto('/')
  await page.getByLabel('ID организации').fill('b7af43ee-4fee-4ceb-b0e6-536b19218e17')
  await page.getByLabel('Электронная почта').fill('qa@example.org')
  await page.getByLabel('Пароль').fill('Only-for-tests-123!')
  await page.getByText('Войти').click()
  await page.getByRole('button', { name: 'Прикрепить документы' }).click()
  const modal = page.getByRole('dialog')
  const done = modal.getByText('Готово')
  const file = (name: string) => ({ name, mimeType: 'text/plain', buffer: Buffer.from('data') })
  const chooser = modal.locator('input[type=file]')
  await chooser.setInputFiles(Array.from({ length: 6 }, (_, i) => file(i + '.txt')))
  await expect(modal.getByRole('alert')).toContainText('до пяти файлов')
  expect(uploads).toEqual([])
  const share = modal.getByLabel('Открыть всей организации при загрузке')
  await expect(share).not.toBeChecked()
  await share.check()
  await chooser.setInputFiles(['first.txt', 'broken.pdf', 'second.txt'].map(file))
  await expect(modal.getByRole('alert')).toContainText('broken.pdf')
  await expect(share).not.toBeChecked()
  await expect(modal.getByText(/Идёт индексация/)).toHaveCount(2)
  await expect(done).toBeDisabled()
  indexed = true
  await expect(done).toBeEnabled({ timeout: 10000 })
  await done.click()
  await page.getByLabel('Вопрос', { exact: true }).fill('Сравни')
  await page.getByLabel('Отправить').click()
  await expect(page.getByText('Оба файла обработаны.')).toBeVisible()
})

test('owner shares a selection by email and revokes organization access independently', async ({
  page,
  request,
}) => {
  test.skip(!process.env.LIVE_API, 'Requires an isolated test API and creates a tenant')
  const password = 'Only-for-tests-123!'
  const email = 'owner' + Date.now() + '@example.org'
  const reader = 'reader' + Date.now() + '@example.org'
  const owner = await (
    await request.post('/api/v1/auth/register', {
      data: { email, password, tenant_name: 'Sharing' },
    })
  ).json()
  const headers = { Authorization: 'Bearer ' + owner.access_token }
  const invite = await (
    await request.post('/api/v1/admin/invitations', {
      headers,
      data: { email: reader, role: 'viewer' },
    })
  ).json()
  const viewer = await (
    await request.post('/api/v1/auth/accept-invite', { data: { token: invite.token, password } })
  ).json()
  async function visible() {
    const res = await request.get('/api/v1/documents', {
      headers: { Authorization: 'Bearer ' + viewer.access_token },
    })
    expect(res.ok()).toBeTruthy()
    return (await res.json()).map((doc: { title: string }) => doc.title).sort()
  }
  for (const name of ['one.txt', 'two.txt']) {
    const res = await request.post('/api/v1/documents', {
      headers,
      multipart: { file: { name, mimeType: 'text/plain', buffer: Buffer.from(name) } },
    })
    expect(res.ok()).toBeTruthy()
  }
  expect(await visible()).toEqual([])
  await page.goto('/')
  await page.getByLabel('ID организации').fill(owner.tenant_id)
  await page.getByLabel('Электронная почта').fill(email)
  await page.getByLabel('Пароль').fill(password)
  await page.getByText('Войти').click()
  await page.getByRole('link', { name: 'Документы' }).click()
  await page.getByLabel('Выбрать one.txt').check()
  await page.getByRole('button', { name: 'Доступ · 1' }).click()
  const modal = page.getByRole('dialog')
  await modal.getByLabel('Поиск получателя').fill(reader)
  await modal.getByLabel('Участник').selectOption({ label: reader })
  page.on('dialog', (d) => d.accept())
  await modal.getByText('Предоставить доступ').click()
  await expect(modal).toHaveCount(0)
  expect(await visible()).toEqual(['one.txt'])
  for (const action of ['Предоставить доступ', 'Отозвать разрешение']) {
    await page.getByText('Выбрать все мои документы').click()
    await page.getByText('Доступ · 2').click()
    await modal.getByLabel('Получатель', { exact: true }).selectOption('organization')
    await modal.getByText(action).click()
    await expect(modal).toHaveCount(0)
    expect(await visible()).toEqual(
      action === 'Предоставить доступ' ? ['one.txt', 'two.txt'] : ['one.txt'],
    )
  }
  await page.getByRole('link', { name: 'Управление' }).click()
  await page.getByRole('button', { name: 'Группы' }).click()
  await page.getByPlaceholder('Название группы').fill('Review')
  await page.getByText('Создать', { exact: true }).click()
  await page.getByText('Состав', { exact: true }).click()
  await modal.getByLabel('Участник').selectOption({ label: reader })
  await modal.getByRole('button', { name: 'Добавить' }).click()
  await expect(modal.getByText('Исключить').first()).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('link', { name: 'Документы' }).click()
  await page.getByLabel('Выбрать two.txt').check()
  await page.getByRole('button', { name: 'Доступ · 1' }).click()
  await modal.getByLabel('Получатель', { exact: true }).selectOption('group')
  await modal.getByLabel('Группа', { exact: true }).selectOption({ label: 'Review' })
  await modal.getByText('Предоставить доступ').click()
  await expect(modal).toHaveCount(0)
  expect(await visible()).toEqual(['one.txt', 'two.txt'])
  await page.getByLabel('Открыть всей организации при загрузке').check()
  await page
    .locator('input[type=file]')
    .setInputFiles({ name: 'shared.txt', mimeType: 'text/plain', buffer: Buffer.from('shared') })
  await expect(page.locator('pre')).toHaveText('shared')
  expect(await visible()).toEqual(['one.txt', 'shared.txt', 'two.txt'])
  await page.getByRole('button', { name: 'Доступ', exact: true }).click()
  await modal.getByText('Отключить', { exact: true }).click()
  await expect(modal).toHaveCount(0)
  expect(await visible()).toEqual(['one.txt', 'two.txt'])
})
