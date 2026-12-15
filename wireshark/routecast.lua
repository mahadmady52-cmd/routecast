-- Wireshark dissector for the ROUTECAST routing protocol (see backend/packets.py).
--
-- Install: copy this file into your personal Lua plugins folder
--   Windows: %APPDATA%\Wireshark\plugins\
--   Linux/macOS: ~/.local/lib/wireshark/plugins/
-- then restart Wireshark (or Analyze > Reload Lua Plugins).
--
-- Capture the live network on the loopback adapter ("Adapter for loopback traffic capture"
-- with Npcap) and use the display filter:  routecast
-- Handy filters:  routecast.type == 3  (LSAs)   routecast.dv.metric == 32  (poisoned routes)

local INF = 32
local TYPES = { [1] = "HELLO", [2] = "DV_UPDATE", [3] = "LSA", [4] = "LSA_ACK", [5] = "DATA" }

local p = Proto("routecast", "ROUTECAST Routing Protocol")

local f = {
  magic      = ProtoField.string("routecast.magic", "Magic"),
  version    = ProtoField.uint8("routecast.version", "Version"),
  ptype      = ProtoField.uint8("routecast.type", "Type", base.DEC, TYPES),
  seq        = ProtoField.uint32("routecast.seq", "Sequence"),
  sender     = ProtoField.stringz("routecast.sender", "Sender router"),
  -- HELLO
  hello_ms   = ProtoField.uint16("routecast.hello.interval_ms", "Hello interval (ms)"),
  dead_ms    = ProtoField.uint32("routecast.hello.dead_ms", "Dead interval (ms)"),
  seen       = ProtoField.stringz("routecast.hello.neighbor", "Neighbour seen"),
  -- DV
  dv_count   = ProtoField.uint16("routecast.dv.count", "Routes"),
  dv_dest    = ProtoField.stringz("routecast.dv.dest", "Destination"),
  dv_metric  = ProtoField.uint16("routecast.dv.metric", "Metric"),
  -- LSA / ACK
  origin     = ProtoField.stringz("routecast.lsa.origin", "Originating router"),
  lsa_seq    = ProtoField.uint32("routecast.lsa.seq", "LSA sequence"),
  age        = ProtoField.uint16("routecast.lsa.age", "Age (s)"),
  link_count = ProtoField.uint16("routecast.lsa.links", "Links"),
  link_nbr   = ProtoField.stringz("routecast.lsa.neighbor", "Neighbour"),
  link_cost  = ProtoField.uint16("routecast.lsa.cost", "Cost"),
  -- DATA
  src        = ProtoField.stringz("routecast.data.src", "Source"),
  dst        = ProtoField.stringz("routecast.data.dst", "Destination"),
  ttl        = ProtoField.uint8("routecast.data.ttl", "TTL"),
  pid        = ProtoField.uint32("routecast.data.id", "Packet ID"),
  hop_count  = ProtoField.uint8("routecast.data.hops", "Recorded hops"),
  hop        = ProtoField.stringz("routecast.data.hop", "Hop"),
}
p.fields = f

local e_poison = ProtoExpert.new("routecast.poison", "Route advertised as unreachable (metric = infinity)",
                                 expert.group.SEQUENCE, expert.severity.NOTE)
local e_short = ProtoExpert.new("routecast.short", "Truncated ROUTECAST packet",
                                expert.group.MALFORMED, expert.severity.ERROR)
p.experts = { e_poison, e_short }

local function name_at(tvb, off) return tvb(off, 8):stringz() end

local function need(tvb, tree, off, len)
  if tvb:len() < off + len then
    tree:add_proto_expert_info(e_short)
    return false
  end
  return true
end

function p.dissector(tvb, pinfo, root)
  if tvb:len() < 16 or tvb(0, 2):string() ~= "RC" then return 0 end
  pinfo.cols.protocol = "ROUTECAST"
  local ptype = tvb(3, 1):uint()
  local tname = TYPES[ptype] or ("type " .. ptype)
  local sender = name_at(tvb, 8)
  local tree = root:add(p, tvb(), "ROUTECAST " .. tname .. " from " .. sender)

  local hdr = tree:add(tvb(0, 16), "Header")
  hdr:add(f.magic, tvb(0, 2))
  hdr:add(f.version, tvb(2, 1))
  hdr:add(f.ptype, tvb(3, 1))
  hdr:add(f.seq, tvb(4, 4))
  hdr:add(f.sender, tvb(8, 8))

  local off, info = 16, tname .. " " .. sender
  if ptype == 1 then
    if not need(tvb, tree, off, 8) then return tvb:len() end
    tree:add(f.hello_ms, tvb(off, 2)); tree:add(f.dead_ms, tvb(off + 2, 4))
    local n = tvb(off + 6, 2):uint(); off = off + 8
    local names = {}
    for i = 1, n do
      if not need(tvb, tree, off, 8) then break end
      tree:add(f.seen, tvb(off, 8)); names[#names + 1] = name_at(tvb, off); off = off + 8
    end
    info = string.format("HELLO %s, sees [%s]", sender, table.concat(names, ","))
  elseif ptype == 2 then
    if not need(tvb, tree, off, 2) then return tvb:len() end
    local n = tvb(off, 2):uint()
    tree:add(f.dv_count, tvb(off, 2)); off = off + 2
    local poisoned = 0
    for i = 1, n do
      if not need(tvb, tree, off, 10) then break end
      local m = tvb(off + 8, 2):uint()
      local label = string.format("%s: %s", name_at(tvb, off), m >= INF and "infinity" or tostring(m))
      local sub = tree:add(tvb(off, 10), "Route " .. label)
      sub:add(f.dv_dest, tvb(off, 8))
      local mi = sub:add(f.dv_metric, tvb(off + 8, 2))
      if m >= INF then mi:add_proto_expert_info(e_poison); poisoned = poisoned + 1 end
      off = off + 10
    end
    info = string.format("DV_UPDATE %s: %d routes%s", sender, n, poisoned > 0 and (", " .. poisoned .. " unreachable") or "")
  elseif ptype == 3 then
    if not need(tvb, tree, off, 16) then return tvb:len() end
    local origin = name_at(tvb, off)
    local lseq = tvb(off + 8, 4):uint()
    tree:add(f.origin, tvb(off, 8)); tree:add(f.lsa_seq, tvb(off + 8, 4))
    tree:add(f.age, tvb(off + 12, 2)); tree:add(f.link_count, tvb(off + 14, 2))
    local n = tvb(off + 14, 2):uint(); off = off + 16
    local links = {}
    for i = 1, n do
      if not need(tvb, tree, off, 10) then break end
      local sub = tree:add(tvb(off, 10), string.format("Link to %s, cost %d", name_at(tvb, off), tvb(off + 8, 2):uint()))
      sub:add(f.link_nbr, tvb(off, 8)); sub:add(f.link_cost, tvb(off + 8, 2))
      links[#links + 1] = name_at(tvb, off) .. "=" .. tvb(off + 8, 2):uint()
      off = off + 10
    end
    info = string.format("LSA %s#%d [%s] flooded by %s", origin, lseq, table.concat(links, " "), sender)
  elseif ptype == 4 then
    if not need(tvb, tree, off, 12) then return tvb:len() end
    tree:add(f.origin, tvb(off, 8)); tree:add(f.lsa_seq, tvb(off + 8, 4))
    info = string.format("LSA_ACK %s acks %s#%d", sender, name_at(tvb, off), tvb(off + 8, 4):uint())
    off = off + 12
  elseif ptype == 5 then
    if not need(tvb, tree, off, 22) then return tvb:len() end
    local s, d = name_at(tvb, off), name_at(tvb, off + 8)
    local ttl, id, n = tvb(off + 16, 1):uint(), tvb(off + 17, 4):uint(), tvb(off + 21, 1):uint()
    tree:add(f.src, tvb(off, 8)); tree:add(f.dst, tvb(off + 8, 8)); tree:add(f.ttl, tvb(off + 16, 1))
    tree:add(f.pid, tvb(off + 17, 4)); tree:add(f.hop_count, tvb(off + 21, 1))
    off = off + 22
    local hops = {}
    for i = 1, n do
      if not need(tvb, tree, off, 8) then break end
      tree:add(f.hop, tvb(off, 8)); hops[#hops + 1] = name_at(tvb, off); off = off + 8
    end
    info = string.format("DATA #%d %s -> %s ttl=%d path %s", id, s, d, ttl, table.concat(hops, ">"))
  end
  pinfo.cols.info = info
  return tvb:len()
end

-- Recognise ROUTECAST on the default ports, and anywhere else by its "RC" + version 1 header.
local udp_table = DissectorTable.get("udp.port")
udp_table:add("5200-5299", p)

local function heuristic(tvb, pinfo, root)
  if tvb:len() < 16 or tvb(0, 2):string() ~= "RC" or tvb(2, 1):uint() ~= 1 then return false end
  local ptype = tvb(3, 1):uint()
  if ptype < 1 or ptype > 5 then return false end
  p.dissector(tvb, pinfo, root)
  return true
end
p:register_heuristic("udp", heuristic)
