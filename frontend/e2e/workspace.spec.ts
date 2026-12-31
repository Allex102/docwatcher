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
      calls.push(req.postDataJSON().mode)
      return route.fulfill({
        json: {
          answer: 'Отпуск составляет 28 дней. [2]',
          sources: [{ ...source, version: 1, page_number: 1 }, source],
        },
      })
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
  const me = guest.waitForResponse((resp) => resp.url().endsWith('/auth/me'))
  await guest.getByText('Присоединиться').click()
  const reader = (await (await me).json()).user_id
  await expect(guest.getByText('Что хотите узнать из документов?')).toBeVisible()
  await expect(guest.getByRole('link', { name: 'Управление' })).toHaveCount(0)
  await page.getByRole('link', { name: 'Документы' }).click()
  await page
    .locator('input[type=file]')
    .setInputFiles({
      name: 'shared.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('Общий документ'),
    })
  await expect(page.locator('pre')).toHaveText('Общий документ')
  await page.getByRole('button', { name: 'Доступ', exact: true }).click()
  await page.getByPlaceholder('UUID получателя').fill(reader)
  await page.getByText('Предоставить доступ').click()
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
