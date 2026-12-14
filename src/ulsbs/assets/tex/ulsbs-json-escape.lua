-- SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
-- SPDX-License-Identifier: GPL-3.0-or-later
--
-- Common JSON string escaping for the score and multikey sidecars.
-- This file is part of the 'ulsbs' package.

-- Return escaped contents without quotes. Callers validate input and own any
-- additional Unicode policy; leave every byte other than JSON's required
-- escapes unchanged.
return function(value)
  return (value:gsub('[%z\1-\31\\"]', function(char)
    if char == '"' then return '\\"' end
    if char == '\\' then return '\\\\' end
    return string.format("\\u%04x", string.byte(char))
  end))
end
