-- SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
-- SPDX-License-Identifier: GPL-3.0-or-later
--
-- Coalesce tagged repeat-bar fragments and draw physical continuation cues.
-- This file is part of the 'ulsbs' package.
--
-- Load: dofile(kpse.find_file('ulsbs-repeats.lua')) at the original directlua
-- site in ulsbs-repeats.code.tex, after spacing policy and repeat counters.
-- Requires: LuaTeX node/token/tex APIs and luatexbase; repeat dimensions and
-- numeric policy macros already exist. No require cache or module framework.
-- State: private attributes, traversal helpers and the one-shot gap warning
-- stay in this file's Lua chunk. Execution allocates attributes and globally
-- publishes the same five TeX attribute macros, then registers the named
-- pre_shipout_filter callback once, on file load. Attribute IDs and occurrence
-- IDs are integer tags; height/gap attributes and continuation dimensions are
-- scaled points. TeX owns these policies and can copy/split the tagged lists
-- before shipout. Only the final page's repeat ink is rewritten here.

--[[ Attributes survive boxing and page/column splitting. The primary
attribute identifies a repeat occurrence; the others carry semantic
endpoint and unsplit line-height information to the shipout callback. ]]
local attribute = luatexbase.new_attribute("ulsbs.repeatbar")
local start_attribute = luatexbase.new_attribute("ulsbs.repeatbar.start")
local end_attribute = luatexbase.new_attribute("ulsbs.repeatbar.end")
local height_attribute = luatexbase.new_attribute("ulsbs.repeatbar.height")
local gap_attribute = luatexbase.new_attribute("ulsbs.repeatbar.gap")
token.set_macro("ulsbs@rep@attribute", tostring(attribute), "global")
token.set_macro("ulsbs@rep@startattribute", tostring(start_attribute), "global")
token.set_macro("ulsbs@rep@endattribute", tostring(end_attribute), "global")
token.set_macro("ulsbs@rep@heightattribute", tostring(height_attribute), "global")
token.set_macro("ulsbs@rep@gapattribute", tostring(gap_attribute), "global")

local hlist_id = node.id("hlist")
local vlist_id = node.id("vlist")
local rule_id = node.id("rule")
local glue_id = node.id("glue")
local kern_id = node.id("kern")
local whatsit_id = node.id("whatsit")
local user_defined_subtype = node.subtype("user_defined")

--[[ Return a glue node's actual size after its containing box has applied
stretch or shrink. The fallback supports older LuaTeX node libraries. ]]
local function effective_glue(n, parent)
  if node.effective_glue then
    return node.effective_glue(n, parent)
  end
  return n.width
end

--[[ Add one tagged rule fragment to its physical segment. A segment key is
the repeat occurrence plus absolute horizontal position, so the same
repeat split into two columns on one page forms two independent groups.
Keep both the geometric union and the uppermost rule: that rule becomes
the single solid PDF rectangle emitted for this segment. ]]
local function collect_rule(context, n, x, baseline, parent)
  local repeat_id = node.has_attribute(n, attribute)
  if not repeat_id then
    return
  end
  context.sequence = context.sequence + 1
  -- Glue traversal can produce floats while an overlay uses integer kerns.
  x = math.floor(x + .5)
  local key = tostring(repeat_id) .. ":" .. tostring(x)
  local group = context.groups[key]
  local top = baseline - n.height
  local bottom = baseline + n.depth
  local normal_height = node.has_attribute(n, height_attribute) or n.height
  if not group then
    group = { top = top, bottom = bottom, first = n,
              first_parent = parent, baseline = baseline, rules = {},
               normal_height = normal_height,
               x = x, gap = node.has_attribute(n, gap_attribute)
                 or tonumber(token.get_macro("ulsbs@repeat@minimumgap")) or 131072,
                first_sequence = context.sequence,
                repeat_id = repeat_id, last_sequence = context.sequence,
                has_start = false }
    context.groups[key] = group
  else
    if top < group.top then
      group.top = top
      group.first = n
      group.first_parent = parent
      group.baseline = baseline
      group.normal_height = normal_height
    end
    if bottom > group.bottom then
      group.bottom = bottom
    end
    group.last_sequence = context.sequence
  end
  if node.has_attribute(n, start_attribute) then
    group.has_start = true
  end
  table.insert(group.rules, n)
end

--[[ Record a semantic end-repeat marker in traversal order. Its physical
group is resolved after traversal because the zero-size marker has no
useful horizontal coordinate of its own. ]]
local function collect_end_marker(context, n)
  local repeat_id = node.has_attribute(n, attribute)
  if repeat_id and node.has_attribute(n, end_attribute) then
    context.sequence = context.sequence + 1
    table.insert(context.end_markers,
                 { repeat_id = repeat_id, sequence = context.sequence })
  end
end

local walk_box

--[[ Traverse a horizontal list while tracking the absolute x coordinate
and baseline. Nested boxes are visited recursively; glue must use its final
stretched or shrunk width to keep column positions exact. ]]
local function walk_hlist(list, x, baseline, parent, context)
  local cursor = x
  for n in node.traverse(list) do
    if n.id == rule_id then
      collect_rule(context, n, cursor, baseline, parent)
    elseif n.id == hlist_id or n.id == vlist_id then
      walk_box(n, cursor, baseline + n.shift, context)
    elseif n.id == whatsit_id and n.subtype == user_defined_subtype then
      collect_end_marker(context, n)
    end
    if n.id == glue_id then
      cursor = cursor + effective_glue(n, parent)
    elseif n.id == kern_id then
      cursor = cursor + n.kern
    elseif n.width then
      cursor = cursor + n.width
    end
  end
end

--[[ Traverse a vertical list from its absolute top edge. Box heights,
depths, shifts, glue, and kerns advance the physical y position used to
calculate each rule fragment's top, bottom, and baseline. ]]
local function walk_vlist(list, x, top, parent, context)
  local cursor = top
  for n in node.traverse(list) do
    if n.id == rule_id then
      collect_rule(context, n, x, cursor + n.height, parent)
      cursor = cursor + n.height + n.depth
    elseif n.id == hlist_id or n.id == vlist_id then
      walk_box(n, x + n.shift, cursor + n.height, context)
      cursor = cursor + n.height + n.depth
    elseif n.id == glue_id then
      cursor = cursor + effective_glue(n, parent)
    elseif n.id == kern_id then
      cursor = cursor + n.kern
    elseif n.id == whatsit_id and n.subtype == user_defined_subtype then
      collect_end_marker(context, n)
    end
  end
end

--[[ Dispatch traversal using the reference-point convention of each box
type. Horizontal boxes receive a baseline; vertical boxes receive a
baseline and convert it to their top edge before walking their list. ]]
walk_box = function(box, x, baseline, context)
  if box.id == hlist_id then
    walk_hlist(box.list, x, baseline, box, context)
  elseif box.id == vlist_id then
    walk_vlist(box.list, x, baseline - box.height, box, context)
  end
end

-- Return end positions by segment, without modifying the measured groups.
-- A zero-size marker has no useful x: use the latest preceding segment of
-- its occurrence. Earlier segments on this page are outgoing continuations.
local function segment_ends(groups, markers)
  local ends = {}
  for _, marker in ipairs(markers) do
    local candidate = nil
    for _, group in pairs(groups) do
      if group.repeat_id == marker.repeat_id
         and group.last_sequence < marker.sequence
         and (not candidate
              or group.last_sequence > candidate.last_sequence) then
        candidate = group
      end
    end
    if candidate then
      ends[candidate] = marker.sequence
    end
  end
  return ends
end

-- Given the preceding segment at this x, return the main rule's top (nil
-- means zero the rule), an optional replacement overlay top, and whether to
-- warn about an exhausted interval. All coordinates are page-relative sp.
-- Semantic order excludes nested/ongoing occurrences even if ink overlaps.
local function minimum_gap_ink(group, previous, ends)
  if previous and previous.has_start and ends[previous]
     and group.has_start and ends[group]
     and previous.repeat_id ~= group.repeat_id
     and ends[previous] < group.first_sequence and group.gap > 0 then
    local top = math.min(group.bottom, math.max(group.top, previous.bottom + group.gap))
    local exhausted = top == group.bottom
    if top > group.top then
      if exhausted then return nil, nil, true end
      -- A clipped stroke wholly below the original baseline needs a shifted
      -- overlay instead of a rule with negative height.
      if top > group.baseline then return nil, top end
    end
    return top, nil, exhausted
  end
  return group.top
end

-- Transfer a copy of the retained rule to a zero-size overlay in the shipped
-- list. Its insertion point preserves the original color/direction context.
local function insert_overlay(group, top, bottom)
  local ink = node.copy(group.first)
  ink.height = bottom - top
  ink.depth = 0
  local wrapper = node.new(hlist_id)
  wrapper.width = 0
  wrapper.height = 0
  wrapper.depth = 0
  wrapper.dir = group.first_parent.dir
  wrapper.shift = bottom - group.baseline
  wrapper.list = ink
  group.first_parent.list = node.insert_before(
    group.first_parent.list, group.first, wrapper)
end

-- Rewrite the shipped segment's ink only, without repacking. Place split
-- cues outward from the normal reach; a genuine endpoint needs no cue.
local function rewrite_segment(group, ended, top, overlay_top, dash, gap)
  if not group.has_start then
    top = group.baseline - group.normal_height
    insert_overlay(group, top - 2 * dash - 2 * gap, top - dash - 2 * gap)
    insert_overlay(group, top - dash - gap, top - gap)
  end
  if not ended then
    local bottom = group.bottom
    insert_overlay(group, bottom + gap, bottom + dash + gap)
    insert_overlay(group, bottom + dash + 2 * gap, bottom + 2 * dash + 2 * gap)
  end
  if overlay_top then insert_overlay(group, overlay_top, group.bottom) end
  if top then
    group.first.height = group.baseline - top
    group.first.depth = group.bottom - group.baseline
  end
  for _, rule in ipairs(group.rules) do
    if not top or rule ~= group.first then
      rule.width, rule.height, rule.depth = 0, 0, 0
    end
  end
end

local gap_warning_emitted = false
-- LuaTeX lends the actual page after line, column and page splitting. Measure
-- all segments first (sp, x from the left and y increasing down), then mutate
-- only tagged rule ink and insert overlays into their original lists. Layout
-- is final: no fit probes or splits follow, and no references survive shipout.
local function coalesce_repeat_bars(head)
  local context = { groups = {}, end_markers = {}, sequence = 0 }
  walk_box(head, 0, head.height, context)
  local ends = segment_ends(context.groups, context.end_markers)
  local ordered = {}
  for _, group in pairs(context.groups) do
    ordered[#ordered + 1] = group
  end
  table.sort(ordered, function(a, b) return a.first_sequence < b.first_sequence end)

  local dash = tex.dimen.ulRepeatBarContinuationDashLength
  local gap = tex.dimen.ulRepeatBarContinuationDashGap
  local previous_at_x = {}
  for _, group in ipairs(ordered) do
    local top, overlay_top, exhausted = minimum_gap_ink(group, previous_at_x[group.x], ends)
    if exhausted and not gap_warning_emitted then
      texio.write_nl("term and log", "Package ulsbs Warning: Repeat minimum gap suppressed a bar with no positive stroke.")
      gap_warning_emitted = true
    end
    rewrite_segment(group, ends[group] ~= nil, top, overlay_top, dash, gap)
    previous_at_x[group.x] = group
  end
  return true
end

luatexbase.add_to_callback(
  "pre_shipout_filter", coalesce_repeat_bars, "ulsbs.repeatbars")
