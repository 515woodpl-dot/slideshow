-- Run this once in the Supabase SQL editor (Database -> SQL Editor) after
-- the project is created. Safe to re-run: uses IF NOT EXISTS throughout.

create table if not exists announcements (
  id uuid primary key default gen_random_uuid(),
  title text not null default 'Untitled announcement',
  -- Free-text schedule label, e.g. "11:00 every Thursday". Display-only,
  -- not parsed or enforced by the app.
  time_label text default '',
  -- Ordered array of canvas elements (text, image, shape), each with its
  -- own position/size/style. Shape:
  --   { id, type: "text"|"image"|"shape",
  --     x, y, width, height, rotation,
  --     // text:
  --     text, fontFamily, fontSize, fontWeight, color, align,
  --     // image:
  --     src,
  --     // shape:
  --     shape: "rectangle"|"circle"|"line",
  --     fill, stroke, strokeWidth }
  elements jsonb not null default '[]'::jsonb,
  background_color text not null default '#000000',
  -- Whether this announcement is currently eligible to appear on /display.
  is_active boolean not null default false,
  -- Manual ordering set by the admin ("what shows, and what order").
  sort_order integer not null default 0,
  created_by uuid references auth.users(id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists announcements_sort_order_idx on announcements (sort_order);

-- Keep updated_at current automatically.
create or replace function set_updated_at()
returns trigger as $$
begin
  new.updated_at = now();
  return new;
end;
$$ language plpgsql;

drop trigger if exists announcements_set_updated_at on announcements;
create trigger announcements_set_updated_at
  before update on announcements
  for each row execute function set_updated_at();

-- Row Level Security: the Flask backend talks to this table using the
-- service_role key (which bypasses RLS) after checking the session itself,
-- so this policy set mainly protects against any future direct/client-side
-- access using the anon key.
alter table announcements enable row level security;

drop policy if exists "Public can read active announcements" on announcements;
create policy "Public can read active announcements"
  on announcements for select
  using (is_active = true);
