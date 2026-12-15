import { expect, test, type Page } from '@playwright/test';
import { mockApi } from './fixtures';

// DEP.5: sort behaviour across the TanStack Table v9 migration. v9 resolves
// string sortFn names (and 'auto') only from the registry passed to
// tableFeatures(), so a missing registration silently degrades to 'basic'.
// These assertions pin the visible order for a named sortFn (Devices →
// Device, 'alphanumeric') and a custom sortFn (Queue → State, stateSort).

const DEVICES = ['Bedroom Light', 'Garage Door', 'Living Room Sensor', 'Office Sensor'];

async function deviceOrder(page: Page): Promise<string[]> {
  const rows = await page.locator('#tab-devices tbody tr').allTextContents();
  return rows
    .map(text => DEVICES.find(name => text.includes(name)))
    .filter((name): name is string => name !== undefined);
}

test.beforeEach(async ({ page }) => {
  await mockApi(page);
  await page.goto('/');
});

test('Devices: Device header sorts ascending, then descending', async ({ page }) => {
  await expect(page.getByText('Living Room Sensor')).toBeVisible({ timeout: 5000 });
  const header = page.locator('#tab-devices thead th').filter({ has: page.getByRole('button', { name: 'Device', exact: true }) });
  const button = header.getByRole('button', { name: 'Device', exact: true });

  await button.click();
  await expect(header).toHaveAttribute('aria-sort', 'ascending');
  await expect.poll(() => deviceOrder(page)).toEqual([...DEVICES]);

  await button.click();
  await expect(header).toHaveAttribute('aria-sort', 'descending');
  await expect.poll(() => deviceOrder(page)).toEqual([...DEVICES].reverse());
});

test('Queue: State header uses the custom state order', async ({ page }) => {
  await page.getByRole('button', { name: /Queue/ }).click();
  await expect(page.getByText('bedroom-light').first()).toBeVisible({ timeout: 5000 });
  const header = page.locator('#tab-queue thead th').filter({ has: page.getByRole('button', { name: 'State', exact: true }) });

  const firstRow = page.locator('#tab-queue tbody tr').first();
  const lastRow = page.locator('#tab-queue tbody tr').last();

  // Default sort is State ascending: working first, success (badge "Ready") last.
  await expect(header).toHaveAttribute('aria-sort', 'ascending');
  await expect(firstRow).toContainText(/working|compiling/i);
  await expect(lastRow).toContainText(/success|ready/i);

  await header.getByRole('button', { name: 'State', exact: true }).click();
  await expect(header).toHaveAttribute('aria-sort', 'descending');
  await expect(firstRow).toContainText(/success|ready/i);
  await expect(lastRow).toContainText(/working|compiling/i);
});
