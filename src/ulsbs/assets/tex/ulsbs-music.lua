-- SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
-- SPDX-License-Identifier: GPL-3.0-or-later
--
-- Retained annotation spacing and physical-line geometry for music and bars.
-- This file is part of the 'ulsbs' package.
--
-- Loaded with dofile by ulsbs-music.code.tex as ulsbs_music. TeX renders source
-- once and passes its attribute IDs to setup; Lua measures and adjusts retained
-- nodes, never replaying musical source, meter tokens or visual hooks.
-- Attribute markers and metrics survive node copies; node properties hold
-- derived line geometry and glue snapshots. Interned configuration snapshots
-- preserve scoped bar, repeat and spacing policy after TeX groups have ended.
-- The paragraph callback resolves physical-line geometry; finish_verse applies
-- stanza-wide minima, fits line extents and repairs glue in the caller's box.
-- TeX retains ownership of that box and its nodes throughout both phases.
-- Opt-in explanations use the same geometry for the TeX log and compiler report.

local M = {}

-- Bind the TeX-allocated attribute IDs and install the paragraph callback once.
-- Public helpers share this setup's configuration store and retained-node metrics.
function M.setup(a)
  local hlist, vlist, rule, glue = node.id('hlist'), node.id('vlist'), node.id('rule'), node.id('glue')
  local glyph, kern, whatsit = node.id('glyph'), node.id('kern'), node.id('whatsit')
  local penalty, disc = node.id('penalty'), node.id('disc')
  local color_stack = node.subtype('pdf_colorstack')
  local glue_types, configs, config_ids = {}, {}, {}
  for id, name in pairs(node.subtypes('glue')) do glue_types[name] = id end
  -- Round scaled-point geometry, diagnosing nonfinite or out-of-range results.
  local function rounded(value)
    if value ~= value or value == math.huge or value == -math.huge or math.abs(value) > 1073741823 then
      tex.error('ulsbs: configured bar geometry exceeds the TeX dimension range',
        {'Reduce the bar scale or the selected reference height.'})
      return 0
    end
    return math.floor(value + .5)
  end
  -- Supply the ambient capital-A height when no retained lyric metric is found.
  local function capital_a()
    local current = font.getfont(font.current())
    local char = current and current.characters and current.characters[65]
    return char and char.height or 0
  end
  -- Obtain a mutable property table without discarding another owner's fields.
  local function property(n)
    local p = node.getproperty(n)
    if not p then p = {}; node.setproperty(n, p) end
    return p
  end
  local function first_of(id, list)
    for n in node.traverse_id(id, list) do return n end
  end
  -- Exclude dimensionless wrappers, notably multikey's alternate PDF overlays.
  local function visible_box(n)
    return n.width ~= 0 or n.height ~= 0 or n.depth ~= 0
  end
  -- Find a positive retained metric or snapshot ID through visible box contents.
  local function find_attribute(list, attribute)
    for n in node.traverse(list) do
      local value = node.has_attribute(n, attribute)
      if value and value > 0 then return value end
      if (n.id == hlist or n.id == vlist) and visible_box(n) then
        value = find_attribute(n.list, attribute)
        if value then return value end
      elseif n.id == disc and n.replace then
        value = find_attribute(n.replace, attribute)
        if value then return value end
      end
    end
  end
  -- Intern an immutable snapshot of the current scoped geometry and spacing
  -- settings; return its attribute-safe ID, reusing identical configurations.
  function M.capture_config()
    local config = {measure = {}, repetition = {}}
    local key = {}
    for _, kind in ipairs({'measure', 'repeat'}) do
      local target = kind == 'measure' and config.measure or config.repetition
      for level = 0, 3 do
        local prefix = 'ulsbs@' .. kind .. '@'
        local selected = tonumber(token.get_macro(prefix .. 'level@' .. level))
        local scale = tonumber(token.get_macro(prefix .. 'scale@' .. level))
        assert(selected and scale, 'bar configuration must be initialized')
        target[level] = {level = selected, scale = scale}
        key[#key + 1] = selected .. ':' .. scale
      end
    end
    config.minimum = token.get_macro('ulsbs@bar@verseminimum') == '1'
    config.bottom = tonumber(token.get_macro('ulsbs@repeat@bottomscale'))
    config.gap = tonumber(token.get_macro('ulsbs@repeat@minimumgap'))
    config.linegap = tonumber(token.get_macro('ulsbs@verse@minimumgap'))
    config.font_leading = token.get_macro('ulsbs@verse@fontleading') == '1'
    config.topgap = tonumber(token.get_macro('ulsbs@verse@baselinetotopgap'))
    key[#key + 1] = tostring(config.minimum) .. ':' .. config.bottom .. ':' .. config.gap .. ':' .. config.linegap
    key[#key + 1] = tostring(config.font_leading) .. ':' .. config.topgap
    key = table.concat(key, '/')
    local id = config_ids[key]
    if not id then id = #configs + 1; configs[id] = config; config_ids[key] = id end
    return id
  end
  -- Prefer the node's captured policy over settings in the current TeX scope.
  local function configuration(n)
    return configs[node.has_attribute(n, a.config)] or configs[M.capture_config()]
  end
  -- Seed measure/repetition ink from level-zero policy before line breaking.
  -- The capital-A reference (lyric or alternate chord font) and result are in sp.
  function M.initial_height(kind, reference_a)
    return rounded(configs[M.capture_config()][kind][0].scale * reference_a)
  end
  -- Seed repeat low hang from the retained lyric capital-A height.
  function M.initial_depth(lyric_a)
    return rounded(configs[M.capture_config()].bottom * lyric_a)
  end
  -- Freeze the current policy on the measure box in TeX register id.
  function M.tag_measure(id)
    node.set_attribute(tex.box[id], a.config, M.capture_config())
  end

  -- Look past the one glue node TeX will remove, unless its width was authored
  -- with \lyrspace. Check before removal so even an explicit zero is preserved.
  function M.measure_bar_uses_default_gap()
    local n = tex.nest.top.tail
    if n and n.id == glue then
      if node.has_attribute(n, a.explicit_space) then return false end
      n = n.prev
    end
    return n and n.id == vlist and node.has_attribute(n, a.measure) ~= nil
  end

  -- Mark independent horizontal parts before TeX overlays them. Most parts use
  -- their retained box dimensions. Beats hide their real extents from TeX.
  function M.tag_spacing_part(id, width, top, bottom)
    local box = tex.box[id]
    width = width or box.width
    if width <= 0 then return end
    node.set_attribute(box, a.spacing_part, width)
    if top then
      node.set_attribute(box, a.spacing_top, top)
      node.set_attribute(box, a.spacing_bottom, bottom)
    end
  end

  -- The enclosing voice box extends down to its baseline even when every note
  -- is raised. The retained circle markers give the height of the actual lane.
  local function visit_circles(list, raise, visit)
    for n in node.traverse_id(hlist, list) do
      local baseline = raise - n.shift
      local center = node.has_attribute(n, a.note_center)
      if center then
        visit(n, baseline, center, assert(node.has_attribute(n, a.note_radius)))
      elseif visible_box(n) then
        visit_circles(n.list, baseline, visit)
      end
    end
  end
  function M.tag_spacing_voice(id)
    local box = tex.box[id]
    if box.width <= 0 then return end
    local top, bottom
    visit_circles(box.list, 0, function(_, baseline, center, radius)
      local y = baseline + center
      top = math.max(top or y, y + radius)
      bottom = math.min(bottom or y, y - radius)
    end)
    M.tag_spacing_part(id, box.width, top or 0, bottom or 0)
  end

  local function continuation(n)
    return n and n.id == penalty and node.has_attribute(n, a.spacing)
  end
  local function marked_space(n)
    return n and n.id == glue and node.has_attribute(n, a.spacing)
      and n.shrink_order == 0 and n.shrink >= 0 and n.shrink <= n.width
  end

  local function check_space_range(scale, width)
    if scale ~= math.huge and width <= 1073741823 then return true end
    tex.error('ulsbs: scaled lyric space exceeds the TeX dimension range',
      {'Use a smaller multiplier for \\lyrspace.'})
  end

  local function fixed_kern(width)
    local n = node.new(kern, 1)
    n.kern = width
    return n
  end

  local function with_dash(dash, left, right)
    local before, after = fixed_kern(left), fixed_kern(right)
    local ink = node.copy(dash)
    node.insert_after(before, before, ink)
    node.insert_after(before, ink, after)
    return before
  end

  -- A zero advance alone does not distinguish an empty lyric from a visible
  -- overprint (including inside a dimensionless \smash or \rlap).
  local function empty_lyrics(list)
    for n in node.traverse(list) do
      if n.id == hlist or n.id == vlist then
        if not empty_lyrics(n.list) then return false end
      elseif n.id == disc then
        if not (empty_lyrics(n.pre) and empty_lyrics(n.post) and empty_lyrics(n.replace)) then return false end
      -- Struts and scoped color changes do not print lyric ink. Treat opaque
      -- PDF operations as boundaries rather than assuming they are invisible.
      elseif n.id == glyph or (n.id == rule and n.width ~= 0)
          or (n.id == whatsit and n.subtype ~= color_stack) then
        return false
      end
    end
    return true
  end

  function M.lyric_box_is_empty(id)
    return empty_lyrics(tex.box[id].list)
  end

  function M.scale_space(scale, mark)
    local space = tex.nest.top.tail
    if not space or space.id ~= glue then return end
    if scale ~= 1 then
      local w, stretch, shrink = space.width * scale, space.stretch * scale, space.shrink * scale
      if not check_space_range(scale, math.max(math.abs(w), math.abs(stretch), math.abs(shrink))) then return end
      node.setglue(space, math.floor(w + .5), math.floor(stretch + .5), math.floor(shrink + .5),
        space.stretch_order, space.shrink_order)
    end
    local anchor = space.prev
    if anchor and anchor.id == vlist and node.has_attribute(anchor, a.lyric_free) then
      -- Keep the anchor's advance for wraps. Only the remaining glue may
      -- shrink, so the following text never moves into the annotation's width.
      space.width = math.max(0, space.width - anchor.width)
      if space.shrink > space.width then space.shrink, space.shrink_order = space.width, 0 end
    end
    node.set_attribute(space, a.explicit_space, 1)
    if mark then node.set_attribute(space, a.spacing, 0) end
  end

  -- A starred gap owns its hyphen, including when a preceding annotation
  -- (replayed or explicit) has already reserved width without emitting lyrics.
  function M.continuation_space(dash_id, space, scale, break_cost)
    space = space * scale
    if not check_space_range(scale, space) then return end
    space = math.floor(space + .5)
    local dash, gap, guards = tex.box[dash_id], 0, {}
    local n = tex.nest.top.tail
    while n do
      local advance = node.has_attribute(n, a.lyric_advance)
      if not advance then break end
      if n.id == vlist then
        if advance == 0 then
          gap = gap + n.width
        else
          -- The automatic (not authored) dash carries the natural annotation
          -- width. Restore that width before taking the midpoint of the gap.
          local top, row
          for box in node.traverse_id(hlist, n.list) do
            if top then row = box; break end
            top = box
          end
          if row then
            local old_dash = node.tail(row.list)
            if old_dash and old_dash.id == glue then old_dash = old_dash.prev end
            local ink = old_dash and node.has_attribute(old_dash, a.lyric_advance)
            if ink then
              row.list = node.remove(row.list, old_dash)
              node.flush_node(old_dash)
              local width = math.max(advance, ink)
              n.width, row.width, top.width = width, width, width
              row.glue_set = 0
            end
          end
          node.unset_attribute(n, a.spacing)
          gap = gap + n.width - advance
          break
        end
      elseif n.id == penalty then
        guards[#guards + 1] = n
      elseif n.id ~= glue or n.width ~= 0 or n.stretch ~= 0 or n.shrink ~= 0 then
        break
      end
      n = n.prev
    end
    for _, guard in ipairs(guards) do guard.penalty = 10000 end

    local width = math.max(gap + space, dash.width)
    local left = math.floor((width - dash.width) / 2)
    local wrap = node.new(disc)
    wrap.penalty = break_cost
    wrap.replace = with_dash(dash, left - gap, width - left - dash.width)
    -- At a break, use the already reserved end of the line if the glyph fits.
    wrap.pre = with_dash(dash, -math.min(dash.width, gap), 0)
    node.set_attribute(wrap, a.star_space, space)
    node.set_attribute(wrap, a.star_gap, gap)
    node.write(wrap)
  end

  -- The only transparent nodes are retained lyric-free annotations, a measure
  -- box, and the zero-width scaffolding installed by those two renderers.
  local function star_separator(n)
    local annotation = node.has_attribute(n, a.lyric_advance) == 0
    local synthetic = node.has_attribute(n, a.star_separator)
    if n.id == vlist then
      if node.has_attribute(n, a.lyric_free) then return 'box' end
      if node.has_attribute(n, a.measure) == 1 then return 'bar' end
    elseif (n.id == penalty and (annotation or synthetic)) or
        (n.id == glue and synthetic and n.width == 0 and n.stretch == 0 and n.shrink == 0) then
      return 'guard'
    end
  end

  local function measure_rule(bar)
    local row
    for item in node.traverse_id(hlist, bar.list) do row = item end
    return assert(first_of(rule, row.list), 'measure bar must contain its retained rule'), row
  end

  -- The initial rule may be flat even if a line with notation (or stanza
  -- minimum) will draw it. Reserve clearance only for reachable line levels.
  local function measure_may_draw(bar, paragraph_info)
    local config = configuration(bar)
    local lyric_a = node.has_attribute(bar, a.lyric_a)
    if not lyric_a or lyric_a <= 0 then lyric_a = capital_a() end
    local meter = bar.height - measure_rule(bar).height
    local threshold = meter - bar.shift + .5
    local function draws(policy)
      if policy.level == 0 then return policy.scale * lyric_a >= threshold end
      -- A promoted lyric line can get its chord reference from a later
      -- paragraph in the stanza, which is not yet available to the breaker.
      if config.minimum and policy.level == 1 then return true end
      local ref = paragraph_info().refs[policy.level]
      return not ref or ref.bottom + policy.scale * ref.base >= threshold
    end
    if draws(config.measure[0]) then return true end
    local info = paragraph_info()
    for level = 1, math.max(info.level, config.minimum and 1 or 0) do
      if draws(config.measure[level]) then return true end
    end
    return false
  end

  -- Select the dash's left edge before line breaking. The rule is centered in
  -- its retained box even when a meter label makes the box wider than the ink.
  local function star_position(width, dash, gap, bar, bar_x, paragraph_info)
    local center = math.floor((width - gap - dash.width) / 2)
    if not bar or dash.width == 0 or not measure_may_draw(bar, paragraph_info) then
      return math.max(center, -gap), math.max(0, dash.width - width - gap), 0
    end
    local stroke = measure_rule(bar).width
    local padding = math.ceil(dash.width / 4)
    local left = math.floor(bar_x + (bar.width - stroke) / 2) - padding - dash.width
    local right = math.ceil(bar_x + (bar.width + stroke) / 2) + padding
    local left_extra = math.max(0, -gap - left)
    local right_extra = math.max(0, right + dash.width - width)
    if left_extra > 0 and right_extra > 0 then
      if left_extra <= right_extra then return -gap, left_extra, 0 end
      return right, 0, right_extra
    end
    local on_left, on_right = math.min(center, left), math.max(center, right)
    if left_extra == 0 and (right_extra > 0 or center - on_left <= on_right - center) then
      return on_left, 0, 0
    end
    return on_right, 0, 0
  end

  -- Replace a matched run with one discretionary. Its no-break list keeps the
  -- authored spacing; its broken lists keep the existing box advances without
  -- that spacing, with the bar (if any) on the following line. Copy retained
  -- boxes, not musical source: only one of the alternatives is ever printed.
  local function merge_star_run(head, first, last, paragraph_info)
    local gap = node.has_attribute(first, a.star_gap)
    local dash = first.pre.next
    local width, bar, bar_x = 0
    for n in node.traverse(first) do
      local space = node.has_attribute(n, a.star_space)
      local kind = not space and star_separator(n)
      if kind == 'bar' then bar, bar_x = n, width end
      width = width + (space or ((kind == 'box' or kind == 'bar') and n.width) or 0)
      if n == last then break end
    end
    local x, left_extra, right_extra = star_position(width, dash, gap, bar, bar_x, paragraph_info)
    if not check_space_range(1, width + left_extra + right_extra) then return head end

    local broken_left, broken_right, unbroken = {}, {}, {}
    local function append(list, n)
      local tail = list.tail
      if tail then tail.next, n.prev = n, tail else list.head = n end
      list.tail = node.tail(n)
    end
    local advance, trailing = 0, gap
    local side = broken_left
    for n in node.traverse(first) do
      local space = node.has_attribute(n, a.star_space)
      local kind = not space and star_separator(n)
      if kind == 'bar' then side = broken_right end
      if kind == 'box' or kind == 'bar' then
        append(unbroken, node.copy(n))
        append(side, node.copy(n))
        advance = advance + n.width
        if side == broken_left then trailing = trailing + n.width end
      elseif space then
        if n == first then space = space + left_extra end
        if n == last then space = space + right_extra end
        if space > 0 then append(unbroken, fixed_kern(space)); advance = advance + space end
      end
      if n == last then break end
    end
    -- Place the zero-advance dash before the following lyric; the negative
    -- kern can reach back across annotation boxes and the authored spaces.
    append(unbroken, with_dash(dash, x - advance, advance - x - dash.width))
    append(broken_left, with_dash(dash, -math.min(dash.width, trailing), 0))

    local wrap = node.new(disc)
    wrap.penalty = first.penalty
    wrap.pre, wrap.post, wrap.replace = broken_left.head, broken_right.head, unbroken.head
    -- If the final physical line ends up with no bar ink, recenter the dash
    -- without changing the horizontal advance used by the line breaker.
    local center = math.floor((advance - gap - dash.width) / 2)
    if bar and center ~= x then node.set_attribute(wrap, a.star_center, center - x) end
    head = node.insert_before(head, first, wrap)
    local n, stop = first, last.next
    while n ~= stop do
      local next_node = n.next
      head = node.remove(head, n)
      node.flush_node(n)
      n = next_node
    end
    return head
  end

  local function merge_star_spaces(head, paragraph_bounds)
    local bounds
    local function paragraph_info()
      if not bounds then bounds = paragraph_bounds(head) end
      return bounds
    end
    local current = head
    while current do
      if current.id == disc and node.has_attribute(current, a.star_space) then
        local last, bars, crossed = current, 0, 0
        local n = current.next
        while n do
          if n.id == disc and node.has_attribute(n, a.star_space) then
            last, bars = n, crossed
          else
            local kind = star_separator(n)
            if not kind then break end
            if kind == 'bar' then crossed = crossed + 1 end
          end
          n = n.next
        end
        local next_node = last.next
        if last ~= current and bars <= 1 then
          head = merge_star_run(head, current, last, paragraph_info)
        end
        current = next_node
      else
        current = current.next
      end
    end
    return head
  end

  -- Read a candidate's two retained rows and actual bands relative to the
  -- annotation baseline. The source scanner excludes offsets and adjacent runs,
  -- so all parts of this anchor start at the same horizontal position.
  local function spacing_anchor(stack, padding)
    local top, row
    for n in node.traverse_id(hlist, stack.list) do
      if not top then top = n else row = n; break end
    end
    local lyric = row and row.list
    if not lyric or lyric.id ~= hlist then return end
    local dash, printed
    for n in node.traverse(lyric.next) do
      if n.id == hlist then dash, printed = n, true
      elseif n.id == disc then dash = n.pre end
    end
    if not dash then return end
    local bands, empty_slot = {}, false
    local function parts(list, raise)
      for n in node.traverse_id(hlist, list) do
        local baseline = raise - n.shift
        local width = node.has_attribute(n, a.spacing_part)
        if width then
          local low = baseline + (node.has_attribute(n, a.spacing_bottom) or -n.depth)
          local high = baseline + (node.has_attribute(n, a.spacing_top) or n.height)
          if low < high then
            bands[#bands + 1] = {low = low, high = high, width = width}
          else
            -- A voice containing only authored empty slots has no band to test.
            empty_slot = true
          end
        elseif visible_box(n) then
          parts(n.list, baseline)
        end
      end
    end
    parts(top.list, 0)
    if empty_slot or #bands == 0 then return end
    return {stack = stack, row = row, lyric = lyric, dash = dash, printed = printed or false,
      padding = math.max(padding, dash.width), bands = bands}
  end

  -- Change only the horizontal advances. The annotation row is already flush
  -- left; the two original row baselines, ink, and wrappers are kept intact.
  local function set_advance(anchor)
    local row, lyric, width = anchor.row, anchor.lyric, anchor.advance
    if width == anchor.stack.width and (anchor.hyphen or false) == anchor.printed then return end
    local dash = anchor.hyphen and node.copy(anchor.dash)
    local rest = lyric.next
    lyric.next, rest.prev = nil, nil
    node.flush_list(rest)
    local gap = width - lyric.width
    if dash then
      local before = node.new('kern')
      before.kern = math.floor((gap - dash.width) / 2)
      node.insert_after(lyric, lyric, before)
      node.insert_after(lyric, before, dash)
      gap = gap - before.kern - dash.width
    end
    if gap ~= 0 then
      local after = node.new('kern')
      after.kern = gap
      node.insert_after(lyric, node.tail(lyric), after)
    end
    row.width, anchor.stack.width = width, width
  end

  -- Replace a glue breakpoint only when annotation ink needs extra width at
  -- the end of the broken line. On an unbroken line the glue retains its normal
  -- stretch/shrink; at the disc break TeX discards both the guard and the glue.
  local function protect_space(head, space, padding)
    local wrap = node.new(disc)
    wrap.penalty = 0
    local reserve = node.new(hlist)
    reserve.width = padding
    wrap.pre = reserve
    local guard = node.new(penalty)
    guard.penalty = 10000
    head = node.insert_before(head, space, wrap)
    return (node.insert_before(head, space, guard))
  end

  -- Greedily place syllables against all earlier bands. Test marked spaces at
  -- minimum width so justification cannot squeeze their annotations together.
  local function space_run(head, run, available)
    if #run < 2 then return head end
    local previous, x, right, original, line_start, placed = nil, 0, 0, 0, 0, {}
    for _, anchor in ipairs(run) do
      original = original + anchor.stack.width
      anchor.hyphen, anchor.breakable = nil, nil
      if previous then
        local link = previous.link
        local space = link.id == glue and link
        if space then
          previous.wrap_padding = math.max(0, right - x)
          if x + previous.wrap_padding - line_start > available then return end
          local minimum = space.width - space.shrink
          x, original = x + minimum, original + minimum
        end
        local clearance = 0
        for _, band in ipairs(anchor.bands) do
          for _, older in ipairs(placed) do
            if band.low < older.high and older.low < band.high then
              clearance = math.max(clearance, older.right - x)
            end
          end
        end
        if space then
          previous.space_extra = clearance
          x = x + clearance
          line_start = x
        else
          if clearance > 0 then
            if previous.dash.height > previous.row.height or previous.dash.depth > previous.row.depth then return end
            local gap = clearance + previous.padding
            previous.advance, previous.hyphen = previous.advance + gap, true
            x = x + gap
          end
          -- A synthetic break is safe only when no earlier ink protrudes.
          previous.breakable = previous.hyphen and right <= x
        end
      end
      for _, band in ipairs(anchor.bands) do
        local edge = x + band.width
        right = math.max(right, edge)
        placed[#placed + 1] = {low = band.low, high = band.high, right = edge}
      end
      anchor.advance = anchor.lyric.width
      x = x + anchor.advance
      previous = anchor
    end
    local terminal = run[#run]
    terminal.advance = math.max(terminal.stack.width, right - (x - terminal.advance))
    x = x + terminal.advance - terminal.lyric.width
    if x > original or x - line_start > available then return end
    for _, anchor in ipairs(run) do
      set_advance(anchor)
      local link = anchor.link
      if link then
        if link.id == glue then
          if anchor.space_extra > 0 then link.width = link.width + anchor.space_extra end
          if anchor.wrap_padding > 0 then head = protect_space(head, link, anchor.wrap_padding) end
        else
          link.penalty = anchor.breakable and continuation(link) or 10000
        end
      end
    end
    return head
  end

  -- Read a whole word before allowing it to join another across a marked space.
  -- An unsupported word must not disable compaction of its valid neighbors.
  local function read_word(current)
    local word = {}
    while current and current.id == vlist do
      local padding = node.has_attribute(current, a.spacing)
      if not padding then return end
      local anchor = spacing_anchor(current, padding)
      if not anchor then return end
      word[#word + 1] = anchor
      if not continuation(current.next) then return word end
      anchor.link = current.next
      current = current.next.next
    end
  end

  local paragraph_bounds
  luatexbase.add_to_callback('pre_linebreak_filter', function(head)
    local available, current = nil, head
    while current do
      if current.id == vlist and not continuation(current.prev) then
        local word = read_word(current)
        if word then
          if not available then
            available = tex.hsize - math.max(tex.skip.leftskip.width, 0)
              - math.max(tex.skip.rightskip.width, 0) - math.abs(tex.hangindent)
            for _, line in ipairs(tex.parshape or {}) do available = math.min(available, line[2]) end
          end
          local last, words, run = word[#word], {word}, {}
          for _, anchor in ipairs(word) do run[#run + 1] = anchor end
          while marked_space(last.stack.next) do
            local space = last.stack.next
            local next_word = read_word(space.next)
            if not next_word then break end
            last.link = space
            last = next_word[#next_word]
            words[#words + 1] = next_word
            for _, anchor in ipairs(next_word) do run[#run + 1] = anchor end
          end
          local fitted = space_run(head, run, available)
          if fitted then
            head = fitted
          elseif #words > 1 then
            for _, part in ipairs(words) do
              part[#part].link = nil
              head = space_run(head, part, available) or head
            end
          end
          current = last.stack
        end
      end
      current = current.next
    end
    return merge_star_spaces(head, paragraph_bounds)
  end, 'ulsbs-annotation-spacing')

  -- Walk horizontal material at its final positions, including justified glue
  -- in the line and glue/kerns inside overlays. Broken discretionary material
  -- is already in the line; unbroken discretionaries use their replacement.
  local function walk_at(box, x, baseline, visit, list, all_branches)
    for n, id in node.traverse(list or box.list) do
      if id == glue then
        x = x + node.effective_glue(n, box)
      elseif id == kern then
        x = x + n.kern
      elseif id == disc then
        if all_branches then
          if n.pre then walk_at(box, x, baseline, visit, n.pre, true) end
          if n.post then walk_at(box, x, baseline, visit, n.post, true) end
        end
        if n.replace then x = walk_at(box, x, baseline, visit, n.replace, all_branches) end
      elseif id == hlist or id == vlist then
        visit(n, id, x, baseline - n.shift, n.width)
        x = x + n.width
      elseif id == glyph then
        local width = n.width
        if n.expansion_factor ~= 0 then width = node.rangedimensions(box, n, n.next) end
        visit(n, id, x + n.xoffset, baseline + n.yoffset, width)
        x = x + width
      elseif id == rule then
        visit(n, id, x, baseline, n.width)
        x = x + n.width
      end
    end
    return x
  end

  -- Only lyric material can demand clearance. Do not mistake a bar, prep mark,
  -- repeat prefix, raw no-lyrics annotation or PDF alternate for lyrics.
  local function lyric_material(n, id)
    if id == hlist or id == vlist then
      return visible_box(n) and not (node.has_attribute(n, a.annotation)
        or node.has_attribute(n, a.measure) or node.has_attribute(n, a.inline_repeat)
        or node.has_attribute(n, a.prep) or node.has_attribute(n, a.repeat_prefix))
    end
    return id == glyph or not node.has_attribute(n, a.repetition)
  end

  -- Resolve each physical line once. Independent raised/lowered wrappers keep
  -- separate annotation baselines, but a horizontal overhang can still reach
  -- neighboring lyrics. Raw no-lyrics runs retain their authored placement.
  -- If reporting, return the strongest ink-driven lift on the line (in sp).
  local function align_line(line, report, upper_lifts)
    local groups, highest = {}, -math.huge
    local collect
    collect = function(n, id, x, y)
      if id == vlist and node.has_attribute(n, a.annotation) then
        local row = first_of(hlist, n.list)
        if not row then return end
        local lyric = first_of(hlist, row.next)
        if lyric and lyric.width > 0 then highest = math.max(highest, y + lyric.height) end
        local baseline = n.height - row.height
        local group = groups[y]
        if not group then group = {baseline = baseline, rows = {}}; groups[y] = group end
        group.baseline = math.max(group.baseline, baseline)
        group.rows[#group.rows + 1] = {box = n, row = row, baseline = baseline, x = x,
          limit = lyric and node.has_attribute(lyric, a.clearance_limit),
          gap = lyric and node.has_attribute(lyric, a.clearance_gap)}
      elseif lyric_material(n, id) then
        if id == hlist and n.list then walk_at(n, x, y, collect, nil, upper_lifts)
        elseif n.width > 0 then highest = math.max(highest, y + n.height) end
      end
    end
    -- Plain lines skip the ink pass entirely. The first walk records only the
    -- maximum lyric height and retained stack positions, not glyph intervals.
    walk_at(line, 0, 0, collect, nil, upper_lifts)
    if not next(groups) then return end

    local lyrics
  local function add_lyric(n, id, x, y, width)
      if id == vlist and node.has_attribute(n, a.annotation) then
        local row = first_of(hlist, n.list)
        local lyric = row and first_of(hlist, row.next)
        if lyric then walk_at(lyric, x + lyric.shift, y, add_lyric, nil, upper_lifts) end
      elseif lyric_material(n, id) then
        if id == hlist and n.list then walk_at(n, x, y, add_lyric, nil, upper_lifts)
        elseif width > 0 then lyrics[#lyrics + 1] = {x, x + width, y + n.height} end
      end
    end
    if upper_lifts then
      lyrics = {}
      walk_at(line, 0, 0, add_lyric, nil, true)
      for _, ink in ipairs(lyrics) do highest = math.max(highest, ink[3]) end
    end
    local strongest
    for y, group in pairs(groups) do
      local nominal = y + group.baseline
      local target = nominal
      local cause
      for _, entry in ipairs(group.rows) do
        if entry.limit and highest > -math.huge then
          local function compare(left, right, bottom, kind)
            -- The tallest lyric anywhere on the line is an upper bound. Only
            -- material that fails this quick test needs horizontal intervals.
            if upper_lifts then
              -- Any line may contain the tallest lyric and may align this ink
              -- with it. Ignore horizontal positions to bound the possible lift.
              target = math.max(target, highest + entry.gap - bottom)
              return
            end
            if nominal + bottom - highest >= entry.limit then return end
            if not lyrics then
              lyrics = {}
              walk_at(line, 0, 0, add_lyric)
            end
            for _, ink in ipairs(lyrics) do
              if left < ink[2] and ink[1] < right then
                local clearance = nominal + bottom - ink[3]
                if clearance < entry.limit then
                  local required = ink[3] + entry.gap - bottom
                  if required > target then
                    target = required
                    if report then
                      cause = {kind = kind, x = math.max(left, ink[1]), clearance = clearance,
                        limit = entry.limit, gap = entry.gap}
                    end
                  end
                end
              end
            end
          end
          local function annotation_ink(n, id, x, baseline, width)
            if id == hlist and visible_box(n) then
              local center = node.has_attribute(n, a.note_center)
              local drop = node.has_attribute(n, a.beat_drop)
              local chord = node.has_attribute(n, a.row) == 1 and node.has_attribute(n, a.spacing_part)
              if center then
                local radius = node.has_attribute(n, a.note_radius)
                local middle = x + width / 2
                compare(middle - radius, middle + radius, baseline + center - radius, 'melody_note')
              elseif drop or chord then
                compare(x, x + width, baseline - (drop or n.depth), drop and 'beat_mark' or 'chord')
              elseif n.list then walk_at(n, x, baseline, annotation_ink, nil, upper_lifts) end
            elseif (id == glyph or id == rule or id == vlist) and width > 0 then
              -- Includes visible custom note tags. Intentionally smashed
              -- alternates have zero dimensions and never reach this branch.
              compare(x, x + width, baseline - n.depth, 'annotation_ink')
            end
          end
          walk_at(entry.row, entry.x + entry.row.shift, 0, annotation_ink, nil, upper_lifts)
        end
      end
      if cause then
        -- Exclude ordinary alignment to the group's shared nominal baseline.
        -- Break ties between wrapper groups by height, not Lua table order.
        cause.lift, cause.baseline = math.ceil(target - nominal), y
        if not strongest or cause.lift > strongest.lift
          or (cause.lift == strongest.lift and y > strongest.baseline) then
          strongest = cause
        end
      end
      for _, entry in ipairs(group.rows) do
        local extra = math.ceil(target - y - entry.baseline)
        if upper_lifts then
          upper_lifts[node.direct.todirect(entry.box)] = math.max(0, extra)
        elseif extra > 0 then
          -- Grow both the gap and outer height so only the annotation row
          -- moves. Lyric baseline, depth, and horizontal advance stay fixed.
          local gap = node.new(kern)
          gap.kern = extra
          entry.box.list = node.insert_after(entry.box.list, entry.row, gap)
          entry.box.height = entry.box.height + extra
        end
      end
    end
    return strongest
  end

  -- Collect effective-original geometry relative to the physical-line baseline.
  -- Logical levels are lyrics (0), chords (1), normal melody (2) and high melody
  -- (3), independent of visual placement. References retain bottom and base
  -- separately: capital-A height for text, actual circle diameter for melody.
  local function inspect_line(line, upper_lifts)
    local info = {level = 0, refs = {}, bars = {}, repetitions = {}, inline_repeats = {}, preps = {}}
    local notes = {}
    -- Keep the reference with the highest unscaled top at this logical level.
    local function reference(level, bottom, base)
      local old = info.refs[level]
      if base > 0 and upper_lifts and old then
        old.bottom, old.base = math.max(old.bottom, bottom), math.max(old.base, base)
      elseif base > 0 and (not old or bottom + base > old.bottom + old.base) then
        info.refs[level] = {bottom = bottom, base = base}
      end
    end
    -- Actual visible chords supersede nominal chord anchors supplied by notes.
    local function chord_reference(bottom, base, actual)
      if actual and not info.chord and not upper_lifts then info.refs[1] = nil; info.chord = true end
      if upper_lifts or actual or not info.chord then reference(1, bottom, base) end
    end
    -- Recover circle ink and nominal lane raises through visible hbox wrappers;
    -- anchor is the annotation baseline and baseline tracks nested box shifts.
    local function circles(list, anchor)
      visit_circles(list, 0, function(n, raised, center, radius)
        local level = node.has_attribute(n, a.note_level) or 2
        local chord_base = anchor + raised - assert(node.has_attribute(n, a.note_raise))
        local base = assert(node.has_attribute(n, a.chord_a))
        chord_reference(chord_base, base, false)
        info.level = math.max(info.level, level)
        local circle = {level = level, bottom = anchor + raised + center - radius,
          base = 2 * radius, anchor = chord_base, center = center,
          normal = node.has_attribute(n, a.normal_raise), high = node.has_attribute(n, a.high_raise)}
        notes[#notes + 1] = circle
        if level >= 2 then reference(level, circle.bottom, circle.base) end
        if upper_lifts then
          -- Either melody reference can be supplied by a nominal fallback on
          -- a line where this circle is visible but the selected lane is not.
          for lane = 2, 3 do
            local raise = lane == 2 and circle.normal or circle.high
            if raise then reference(lane, chord_base + raise + center - radius, circle.base) end
          end
        end
      end)
    end
    -- Read an annotation's visible chord metric and any retained melody circles.
    local function raw_anchor(n, baseline)
      local metric = node.has_attribute(n, a.row)
      if metric then info.annotated = true end
      if metric and metric > 0 then
        local base = node.has_attribute(n, a.chord_a) or find_attribute(n.list, a.chord_a)
        assert(base, 'visible chord must retain its capital-A metric')
        info.level = math.max(info.level, 1)
        chord_reference(baseline, base, true)
      end
      circles(n.list, baseline)
    end
    -- Locate annotation anchors inside the effective-original chord row.
    local function run(list, baseline)
      for n in node.traverse_id(hlist, list) do
        local raised = baseline - n.shift
        if node.has_attribute(n, a.annotation) then raw_anchor(n, raised)
        else run(n.list, raised) end
      end
    end
    -- Collect owned rules/boxes, reading only the first row of layered
    -- annotations so multikey alternatives cannot enlarge original geometry.
    local function collect(list, baseline)
      for n in node.traverse(list) do
        if n.id == disc then
          if upper_lifts then
            collect(n.pre, baseline)
            collect(n.post, baseline)
          end
          local bar_index = #info.bars + 1
          collect(n.replace, baseline)
          local shift = not upper_lifts and n.replace and node.has_attribute(n, a.star_center)
          if shift then
            -- merge_star_run ends the unbroken alternative with kern/dash/kern.
            local after = node.tail(n.replace)
            local before = after.prev.prev
            info.bars[bar_index].dash = {before = before, after = after, shift = shift,
              left = before.kern, right = after.kern}
          end
        elseif n.id == rule and node.has_attribute(n, a.repetition) then
          info.repetitions[#info.repetitions + 1] = {box = n, baseline = baseline}
        elseif n.id == hlist or n.id == vlist then
          local raised = baseline - n.shift
          if node.has_attribute(n, a.prep) then
            info.preps[#info.preps + 1] = {box = n, baseline = baseline}
          elseif node.has_attribute(n, a.inline_repeat) then
            info.inline_repeats[#info.inline_repeats + 1] = {box = n, baseline = raised}
          elseif node.has_attribute(n, a.measure) == 1 then
            info.bars[#info.bars + 1] = {box = n, baseline = raised}
          elseif node.has_attribute(n, a.annotation) then
            if n.id == vlist then
              for row in node.traverse_id(hlist, n.list) do
                local extra = upper_lifts and upper_lifts[node.direct.todirect(n)] or 0
                run(row.list, raised + n.height - row.height + extra)
                break
              end
            else raw_anchor(n, raised) end
          elseif n.id == hlist then collect(n.list, raised) end
        end
      end
    end
    collect(line.list, 0)
    local lyric_a = find_attribute(line.list, a.lyric_a) or capital_a()
    reference(0, 0, lyric_a)
    -- A selected but empty melody lane uses its nominal position and the nearest
    -- visible circle's actual dimensions, not an invisible renderer or phantom row.
    for level = 2, info.level do
      if not info.refs[level] then
        local nearest
        for _, circle in ipairs(notes) do
          if not nearest or math.abs(circle.level - level) < math.abs(nearest.level - level) then
            nearest = circle
          end
        end
        assert(nearest, 'melody level must have a visible reference circle')
        local raise = assert(level == 2 and nearest.normal or nearest.high)
        reference(level, nearest.anchor + raise + nearest.center - nearest.base / 2, nearest.base)
      end
    end
    return info
  end

  -- Borrow the paragraph solely to bound reachable bar strokes before breaking.
  -- No branches are selected and no geometry is mutated by this estimate.
  paragraph_bounds = function(head)
    local box = node.new(hlist)
    box.list = head
    local lifts = {}
    align_line(box, false, lifts)
    local info = inspect_line(box, lifts)
    box.list = nil
    node.free(box)
    return info
  end
  -- Select policy by the line's logical level, then compute bottom + base * scale
  -- from its chosen reference. A stanza chord minimum can promote lyric-only
  -- lines without inventing visible chords or changing their recorded level.
  local function target(info, config, kind, minimum)
    local level = info.level
    if config.minimum and minimum and level == 0 then level = 1 end
    local policy = config[kind][level]
    local ref = info.refs[policy.level] or (policy.level == 1 and minimum)
    assert(ref, 'configured bar reference is unavailable')
    return math.max(0, rounded(ref.bottom + ref.base * policy.scale)), level
  end
  -- Resize only the retained measure rule and its wrappers; preserve the meter's
  -- measured contribution above it, even when that leaves no room for bar ink.
  local function measure_geometry(entry, target_top)
    local bar = entry.box
    local ink, row = measure_rule(bar)
    local meter = bar.height - ink.height
    ink.height = math.max(0, target_top - entry.baseline - meter)
    row.height = ink.height
    bar.height = meter + ink.height
    local dash = entry.dash
    if dash then
      local shift = ink.height == 0 and dash.shift or 0
      dash.before.kern, dash.after.kern = dash.left + shift, dash.right - shift
    end
  end
  -- The upper colon follows visible annotations or the stanza's chord minimum.
  local function inline_repeat_geometry(entry, info, minimum)
    local box = entry.box
    local bar, colon = first_of(rule, box.list), first_of(glyph, box.list)
    local top, level = target(info, configuration(box), 'measure', minimum)
    local reach = math.max(0, top - entry.baseline)
    local height, depth = colon.height, colon.depth
    if info.annotated or level > 0 then
      local dots = first_of(hlist, box.list)
      if not dots then
        dots = node.new(hlist)
        dots.dir, dots.height, dots.depth = box.dir, colon.height, colon.depth
        dots.shift = -node.has_attribute(box, a.inline_raise)
        dots.list = node.copy(colon)
        box.list = node.insert_before(box.list, colon, dots)
      end
      reach = math.max(reach, node.has_attribute(box, a.inline_repeat), dots.height - dots.shift + tex.sp('.5pt'))
      depth = math.max(depth, dots.depth + dots.shift)
    end
    bar.height = reach
    box.height = math.max(reach, height)
    box.depth = math.max(bar.depth, depth)
  end
  -- Apply each bar's captured policy and lift prep markers to the active lane's
  -- bottom, never below their original raise. Repeat reach excludes continuation
  -- overlap, which is preserved separately; low hang uses the lyric reference.
  -- Only the stanza pass requests fit_ink and updates the line's outer extents.
  local function adjust_line(line, info, minimum, fit_ink)
    local config = configuration(line)
    for _, entry in ipairs(info.bars) do
      local cfg = configuration(entry.box)
      measure_geometry(entry, target(info, cfg, 'measure', minimum))
    end
    for _, entry in ipairs(info.inline_repeats) do inline_repeat_geometry(entry, info, minimum) end
    for _, entry in ipairs(info.preps) do
      local ref = info.refs[info.level]
      local fallback = entry.baseline + node.has_attribute(entry.box, a.prep)
      entry.box.shift = entry.baseline - math.max(fallback, ref and info.level > 0 and ref.bottom or fallback)
    end
    for _, entry in ipairs(info.repetitions) do
      local bar = entry.box
      local cfg = configuration(bar)
      local p = property(bar)
      if not p.ulsbs_overlap then
        p.ulsbs_overlap = math.max(0, bar.height - (node.has_attribute(bar, a.normal_height) or bar.height))
      end
      local reach = target(info, cfg, 'repetition', minimum)
      local normal = math.max(0, reach - entry.baseline)
      bar.height = normal + p.ulsbs_overlap
      bar.depth = rounded(info.refs[0].base * cfg.bottom)
      node.set_attribute(bar, a.normal_height, normal)
      node.set_attribute(bar, a.repeat_gap, cfg.gap)
    end
    -- Include owned nested bars explicitly; repeat starts reserve normal reach,
    -- not the extra overlap used solely to join continuation fragments.
    if fit_ink then
      local _, height, depth = node.dimensions(line.list)
      line.height, line.depth = height, depth
      if minimum and config.minimum then
        line.height = math.max(line.height, minimum.bottom + minimum.base)
      end
      for _, entry in ipairs(info.bars) do
        line.height = math.max(line.height, entry.baseline + entry.box.height)
        line.depth = math.max(line.depth, entry.box.depth - entry.baseline)
      end
      for _, entry in ipairs(info.inline_repeats) do
        line.height = math.max(line.height, entry.baseline + entry.box.height)
        line.depth = math.max(line.depth, entry.box.depth - entry.baseline)
      end
      for _, entry in ipairs(info.repetitions) do
        if node.has_attribute(entry.box, a.repetition_start) then
          line.height = math.max(line.height, entry.baseline + node.has_attribute(entry.box, a.normal_height))
        end
        line.depth = math.max(line.depth, entry.box.depth - entry.baseline)
      end
    end
  end
  -- Copy glue values, not a live register whose TeX scope may end before fitting.
  local function skip_spec(skip)
    return {width = skip.width, stretch = skip.stretch, shrink = skip.shrink,
      stretch_order = skip.stretch_order, shrink_order = skip.shrink_order}
  end
  -- The prefix was typeset once, on the first line of the paragraph. Copy its
  -- ink (including color) to wrapped lines at the same x, with no added advance.
  local function repeat_prefix(line)
    local x = line.shift
    for n in node.traverse(line.list) do
      if n.id == hlist and node.has_attribute(n, a.repeat_prefix) then return n, x end
      if n.id == glue then x = x + node.effective_glue(n, line)
      elseif n.id == kern then x = x + n.kern
      elseif n.width then x = x + n.width end
    end
  end
  local function copy_repeat_prefix(line, prefix, x)
    local copy = node.copy(prefix)
    local function continuation_rules(list)
      for n in node.traverse(list) do
        if n.id == rule and node.has_attribute(n, a.repetition) then
          node.unset_attribute(n, a.repetition_start)
          n.height = node.has_attribute(n, a.normal_height)
        elseif n.id == hlist then continuation_rules(n.list) end
      end
    end
    continuation_rules(copy.list)
    copy.width = 0
    local offset = node.new(kern)
    offset.kern = math.floor(x - line.shift + .5)
    local overlay = node.new(hlist)
    overlay.dir = line.dir
    overlay.list = node.insert_before(copy, copy, offset)
    line.list = node.insert_before(line.list, line.list, overlay)
  end
  -- Paragraph phase: capture line policy and baseline glue while still in scope,
  -- then resolve retained ink without repacking or fitting the stanza's lines.
  luatexbase.add_to_callback('post_linebreak_filter', function(head)
    local first_line = first_of(hlist, head)
    local prefix, x
    if first_line then prefix, x = repeat_prefix(first_line) end
    -- Copy before fitting records the first line's authored overlap on its rules.
    if prefix then
      for line in node.traverse_id(hlist, first_line.next) do copy_repeat_prefix(line, prefix, x) end
    end
    local report = token.get_macro('ulsbs@verse@reportmusiclayout') == '1'
    for line in node.traverse_id(hlist, head) do
      node.set_attribute(line, a.config, find_attribute(line.list, a.config)
        or node.has_attribute(line, a.config) or M.capture_config())
      local lift = align_line(line, report)
      local info = inspect_line(line)
      property(line).ulsbs_music = {baseline = skip_spec(tex.skip.baselineskip),
        lineskip = skip_spec(tex.skip.lineskip), limit = tex.dimen.lineskiplimit,
        level = info.level, references = info.refs, geometry = info, layout_lift = lift}
      adjust_line(line, info)
    end
    return head
  end, 'ulsbs-measure-reach')

  local layout_path = os.getenv('ULSBS_MUSIC_LAYOUT_FILE')
  local escape_json
  local kind_labels = {melody_note = 'a melody note', beat_mark = 'a beat mark',
    chord = 'a chord', annotation_ink = 'annotation ink'}
  local spacing_labels = {minimum_ink_gap = 'minimum ink gap',
    baseline_to_top = 'baseline-to-top gap', font_lineskip = 'font lineskip'}

  -- Report retained evidence in physical line order, including wrapped lines.
  -- Song serial/ID and stanza ordinal are supplied by the source lifecycle;
  -- LuaTeX's current input line cannot locate an individual retained annotation.
  function M.report_verse_layout(box_id, song_serial, song_id, stanza)
    local line_number = 0
    local sp_per_pt = 65536
    local id = song_id == '' and '' or string.format(' (id %q)', song_id)
    local records, json_id
    local function add_record(format, ...)
      if not layout_path then return end
      if not records then
        escape_json = escape_json or dofile(kpse.find_file('ulsbs-json-escape.lua', 'tex'))
        json_id = song_id == '' and 'null' or ('"' .. escape_json(song_id) .. '"')
        records = {}
      end
      records[#records + 1] = string.format(format, song_serial, json_id, stanza, ...)
    end
    for line in node.traverse_id(hlist, tex.box[box_id].list) do
      local data = (node.getproperty(line) or {}).ulsbs_music
      if data then
        line_number = line_number + 1
        local lift = data.layout_lift
        if lift then
          local x, amount = lift.x / sp_per_pt, lift.lift / sp_per_pt
          local clearance, limit, gap = lift.clearance / sp_per_pt, lift.limit / sp_per_pt, lift.gap / sp_per_pt
          texio.write_nl('log', string.format(
            'Info: ULSBS music layout: song %d%s, stanza %d, line %d\n'
              .. '  Lifted by %.5fpt for %s near x=%.2fpt.\n'
              .. '  Nominal gap %.5fpt; threshold %.5fpt; fallback gap %.5fpt.\n',
            song_serial, id, stanza, line_number, amount, kind_labels[lift.kind], x, clearance, limit, gap))
          add_record('{"song_number":%d,"song_id":%s,"stanza":%d,"line":%d,"annotation":"%s",'
              .. '"overlap_x_pt":%.5f,"lift_pt":%.5f,"nominal_gap_pt":%.5f,'
              .. '"threshold_pt":%.5f,"fallback_gap_pt":%.5f}\n',
            line_number, lift.kind, x, amount, clearance, limit, gap)
        end
        local spacing = data.layout_spacing
        if spacing then
          local nominal, chosen = data.baseline.width / sp_per_pt, spacing.chosen / sp_per_pt
          local depth, height = spacing.previous_depth / sp_per_pt, spacing.next_height / sp_per_pt
          texio.write_nl('log', string.format(
            'Info: ULSBS interline spacing: song %d%s, stanza %d, lines %d to %d\n'
              .. '  Baseline distance %.5fpt (nominal %.5fpt): %s.\n'
              .. '  Previous depth %.5fpt; next height %.5fpt.\n',
            song_serial, id, stanza, line_number - 1, line_number, chosen, nominal,
            spacing_labels[spacing.reason], depth, height))
          add_record('{"kind":"interline_spacing","song_number":%d,"song_id":%s,"stanza":%d,'
              .. '"previous_line":%d,"line":%d,"nominal_baseline_pt":%.5f,"chosen_baseline_pt":%.5f,'
              .. '"previous_depth_pt":%.5f,"next_height_pt":%.5f,"reason":"%s"}\n',
            line_number - 1, line_number, nominal, chosen, depth, height, spacing.reason)
        end
      end
    end
    -- One append per affected stanza keeps completed evidence available if a
    -- later stanza fails. The compiler provides a fresh path for each pass.
    if records then
      local file, err = io.open(layout_path, 'ab')
      if file then
        local _, write_error = file:write(table.concat(records))
        local _, close_error = file:close()
        err = write_error or close_error
      end
      if err then
        texio.write_nl('log', 'Info: Could not write ULSBS music layout records: ' .. err .. '\n')
        layout_path = nil -- The human-readable entries remain available in the TeX log.
      end
    end
  end

  -- Stanza phase: find a shared chord minimum (actual chords outrank nominal
  -- note anchors), fit marked lines, and repair baseline glue.
  -- box_id is the caller-owned TeX box register; its list stays owned by that box.
  function M.finish_verse(box_id)
    local box = tex.box[box_id]
    if not box.list then return end
    -- Keep each semantic end on its final lyric line, not after a potential
    -- page/column break. Several nested repeats can close on the same line.
    local previous_line, cursor = nil, box.list
    while cursor do
      local next_node = cursor.next
      if cursor.id == hlist and (node.getproperty(cursor) or {}).ulsbs_music then
        previous_line = cursor
      elseif previous_line and cursor.id == whatsit and node.has_attribute(cursor, a.repetition_end) then
        box.list = node.remove(box.list, cursor)
        cursor.prev, cursor.next = nil, nil
        previous_line.list = node.insert_after(previous_line.list, node.tail(previous_line.list), cursor)
      end
      cursor = next_node
    end
    local minimum, actual_chord
    for line in node.traverse_id(hlist, box.list) do
      local data = (node.getproperty(line) or {}).ulsbs_music
      if data then
        -- The same retained lines and references are fitted in the stanza;
        -- neither the stanza minimum nor its bar adjustments move annotations.
        local info = data.geometry
        if info.level > 0 then
          local ref = info.refs[1]
          if info.chord and not actual_chord then minimum = nil; actual_chord = true end
          if info.chord or not actual_chord then
            if not minimum then minimum = {bottom = ref.bottom, base = ref.base}
            else minimum.bottom = math.min(minimum.bottom, ref.bottom); minimum.base = math.max(minimum.base, ref.base) end
          end
        end
      end
    end
    -- Revisit only baseline/lineskip glue between retained lines; unrelated glue
    -- and intervening boxes retain their own layout semantics.
    local report = token.get_macro('ulsbs@verse@reportmusiclayout') == '1'
    local previous_depth, pending, previous_lyric
    for n in node.traverse(box.list) do
      if n.id == glue and (n.subtype == glue_types.baselineskip or n.subtype == glue_types.lineskip) then
        pending = n
      elseif n.id == hlist or n.id == vlist or n.id == rule then
        local data = (node.getproperty(n) or {}).ulsbs_music
        if data then
          adjust_line(n, data.geometry, minimum, true)
          if pending and previous_depth then
            local config = configuration(n)
            local minimum_gap = config.linegap
            local width = data.baseline.width - previous_depth - n.height
            local spec = data.baseline
            pending.subtype = glue_types.baselineskip
            if config.font_leading then
              if width < data.limit then
                spec, width = data.lineskip, data.lineskip.width
                pending.subtype = glue_types.lineskip
              end
            elseif config.topgap > 0 then
              -- Express the baseline-to-top floor as edge-to-edge glue.
              minimum_gap = math.max(minimum_gap, config.topgap - previous_depth)
            end
            -- Keep finite shrink above both clearance floors.
            local floor_wins = previous_lyric and minimum_gap > width
            width = math.max(width, minimum_gap)
            pending.width, pending.stretch, pending.stretch_order = width, spec.stretch, spec.stretch_order
            pending.shrink = spec.shrink_order == 0 and math.min(spec.shrink, width - minimum_gap) or 0
            pending.shrink_order = 0
            if previous_lyric then
              local chosen = previous_depth + width + n.height
              if chosen > data.baseline.width then
                -- A tie keeps the candidate already selected: the ink floor
                -- over an equal top floor, and font lineskip over an equal floor.
                local reason = 'font_lineskip'
                if floor_wins then
                  reason = minimum_gap > config.linegap and 'baseline_to_top' or 'minimum_ink_gap'
                end
                data.layout_spacing = {chosen = chosen, previous_depth = previous_depth,
                  next_height = n.height, reason = reason}
              end
            end
          end
        end
        previous_lyric = report and n.id == hlist and data ~= nil
        previous_depth, pending = n.depth, nil
      end
    end
    -- Borrow the list for natural packing and copy back only box metadata.
    -- Detach it before freeing the temporary shell; the caller still owns it.
    local packed = node.vpack(box.list)
    box.height, box.depth = packed.height, packed.depth
    box.glue_set, box.glue_sign, box.glue_order = packed.glue_set, packed.glue_sign, packed.glue_order
    packed.list = nil
    node.free(packed)
  end
end

return M
