import {
  columnVisibilityFeature,
  createSortedRowModel,
  rowSelectionFeature,
  rowSortingFeature,
  sortFn_alphanumeric,
  sortFn_alphanumericCaseSensitive,
  sortFn_basic,
  sortFn_datetime,
  sortFn_text,
  sortFn_textCaseSensitive,
  tableFeatures,
} from '@tanstack/react-table';

// Shared TanStack Table v9 feature set for every table in the app (Devices,
// Workers, Queue, Queue history, Schedules). v9 makes features opt-in; this
// registers what the v8 tables used implicitly: sorting (with the sorted row
// model), row selection and column visibility. The sort registry keeps the v8
// built-in names so 'auto' and the string sortFn values resolve as before.
export const appTableFeatures = tableFeatures({
  rowSortingFeature,
  rowSelectionFeature,
  columnVisibilityFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns: {
    alphanumeric: sortFn_alphanumeric,
    alphanumericCaseSensitive: sortFn_alphanumericCaseSensitive,
    text: sortFn_text,
    textCaseSensitive: sortFn_textCaseSensitive,
    datetime: sortFn_datetime,
    basic: sortFn_basic,
  },
});

export type AppTableFeatures = typeof appTableFeatures;
