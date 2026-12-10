import { expect, test } from '@playwright/test'

test('operator signs in and opens the map and supply-chain twin', async ({ page }) => {
  const username = process.env.ARES_E2E_USERNAME
  const password = process.env.ARES_E2E_PASSWORD
  expect(username, 'Set ARES_E2E_USERNAME for the demo account').toBeTruthy()
  expect(password, 'Set ARES_E2E_PASSWORD for the demo account').toBeTruthy()

  await page.route('https://tiles.openfreemap.org/**', (route) => route.abort())
  await page.goto('/')
  await page.getByRole('textbox', { name: 'Username' }).fill(username)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()

  await expect(page.getByRole('heading', { name: 'Network overview', level: 1 })).toBeVisible()
  await expect(page.getByText('API connected').first()).toBeVisible()
  await expect(page.getByText('Live updates')).toBeVisible({ timeout: 10_000 })

  await page.getByRole('button', { name: /World map/ }).click()
  await expect(page.getByRole('heading', { name: 'World map', level: 1 })).toBeVisible()

  await page.getByRole('button', { name: /Supply chain twin/ }).click()
  await expect(page.getByRole('heading', { name: 'Supply chain digital twin', level: 1 })).toBeVisible()
})
