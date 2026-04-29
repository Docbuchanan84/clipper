local mp = require "mp"
local utils = require "mp.utils"

local api_url = os.getenv("CLIPPER_API_URL") or "http://127.0.0.1:8000"
local output_dir = os.getenv("CLIPPER_OUTPUT_DIR") or ""
local log_path = os.getenv("CLIPPER_LOG_PATH") or ""
local ranges = {}
local current_in = nil
local overlay = mp.create_osd_overlay("ass-events")
local process_button = { x1 = 0, y1 = 0, x2 = 0, y2 = 0 }

math.randomseed(os.time())

local function log_line(message)
    if log_path == "" then
        return
    end
    local file = io.open(log_path, "a")
    if not file then
        return
    end
    file:write(os.date("%Y-%m-%d %H:%M:%S "), message, "\n")
    file:close()
end

local function ass_escape(value)
    return tostring(value):gsub("\\", "\\\\"):gsub("{", "\\{"):gsub("}", "\\}")
end

local function fmt_time(seconds)
    seconds = math.max(0, tonumber(seconds) or 0)
    local hours = math.floor(seconds / 3600)
    local minutes = math.floor((seconds % 3600) / 60)
    local secs = seconds % 60
    if hours > 0 then
        return string.format("%d:%02d:%06.3f", hours, minutes, secs)
    end
    return string.format("%d:%06.3f", minutes, secs)
end

local function ass_rect(x1, y1, x2, y2, color)
    return string.format("{\\p1\\bord0\\shad0\\1c&H%s&}m %d %d l %d %d l %d %d l %d %d{\\p0}",
        color, x1, y1, x2, y1, x2, y2, x1, y2)
end

local function marker_x(time, duration, x1, x2)
    if not duration or duration <= 0 then
        return x1
    end
    local pct = math.max(0, math.min(1, time / duration))
    return math.floor(x1 + ((x2 - x1) * pct))
end

local function update_overlay()
    local w, h = mp.get_osd_size()
    if not w or w < 1 or not h or h < 1 then
        return
    end

    local duration = mp.get_property_number("duration", 0)
    local now = mp.get_property_number("playback-time", 0)
    local x1 = 80
    local x2 = math.max(x1 + 120, w - 80)
    local y = math.max(70, h - 92)
    local bar_h = 8
    local button_w = 170
    local button_h = 34
    local button_x1 = math.max(16, w - button_w - 30)
    local button_y1 = math.max(16, y - 54)
    process_button = { x1 = button_x1, y1 = button_y1, x2 = button_x1 + button_w, y2 = button_y1 + button_h }

    local data = {}
    table.insert(data, ass_rect(x1, y, x2, y + bar_h, "D8DEE4"))

    for _, range in ipairs(ranges) do
        local sx = marker_x(range.start, duration, x1, x2)
        local ex = marker_x(range["end"], duration, x1, x2)
        if ex < sx then
            sx, ex = ex, sx
        end
        table.insert(data, ass_rect(sx, y - 7, math.max(sx + 2, ex), y + bar_h + 7, "6ED4BD"))
        table.insert(data, ass_rect(sx, y - 13, sx + 3, y + bar_h + 13, "1F9D8E"))
        table.insert(data, ass_rect(ex, y - 13, ex + 3, y + bar_h + 13, "DD6B20"))
    end

    if current_in then
        local ix = marker_x(current_in, duration, x1, x2)
        table.insert(data, ass_rect(ix, y - 17, ix + 4, y + bar_h + 17, "0F766E"))
    end

    local px = marker_x(now, duration, x1, x2)
    table.insert(data, ass_rect(px, y - 20, px + 2, y + bar_h + 20, "FFFFFF"))

    table.insert(data, ass_rect(button_x1, button_y1, button_x1 + button_w, button_y1 + button_h, "0F766E"))
    table.insert(data, string.format("{\\pos(%d,%d)\\an5\\fs18\\b1\\1c&HFFFFFF&}Process Clips",
        button_x1 + math.floor(button_w / 2), button_y1 + math.floor(button_h / 2) + 1))

    local draft = current_in and ("IN " .. fmt_time(current_in) .. " - press O") or "Press I for in, O for out, P to process"
    local status = string.format("%d clips  |  %s", #ranges, draft)
    table.insert(data, string.format("{\\pos(%d,%d)\\an7\\fs18\\b1\\1c&HFFFFFF&\\bord2\\3c&H000000&}%s",
        x1, y - 48, ass_escape(status)))

    overlay.data = table.concat(data, "\n")
    overlay:update()
end

local function set_in()
    current_in = mp.get_property_number("playback-time", 0)
    mp.osd_message("In: " .. fmt_time(current_in), 1.2)
    update_overlay()
end

local function set_out()
    local out_time = mp.get_property_number("playback-time", 0)
    if not current_in then
        mp.osd_message("Set an in point first with I", 1.5)
        return
    end
    if out_time <= current_in then
        mp.osd_message("Out must be after in", 1.5)
        return
    end
    table.insert(ranges, { start = current_in, ["end"] = out_time })
    mp.osd_message("Saved clip " .. #ranges .. ": " .. fmt_time(current_in) .. " to " .. fmt_time(out_time), 1.8)
    current_in = nil
    update_overlay()
end

local function temp_payload_path()
    local temp_dir = os.getenv("TEMP") or os.getenv("TMP") or "."
    local name = string.format("clipper-ranges-%d-%d.json", os.time(), math.random(100000, 999999))
    return utils.join_path(temp_dir, name)
end

local function curl_command(command_name, payload_path, endpoint)
    return utils.subprocess({
        args = {
            command_name,
            "-sS",
            "--fail-with-body",
            "-X",
            "POST",
            "-H",
            "Content-Type: application/json",
            "--data-binary",
            "@" .. payload_path,
            endpoint,
        },
        cancellable = false,
    })
end

local function post_ranges()
    if #ranges == 0 then
        mp.osd_message("No clips to process", 1.5)
        return
    end
    if output_dir == "" then
        mp.osd_message("Missing Clipper output folder", 2)
        return
    end

    local payload_ranges = {}
    for _, range in ipairs(ranges) do
        table.insert(payload_ranges, {
            start = string.format("%.3f", range.start),
            ["end"] = string.format("%.3f", range["end"]),
        })
    end
    local payload = utils.format_json({ output_dir = output_dir, ranges = payload_ranges })
    local payload_path = temp_payload_path()
    local file = io.open(payload_path, "w")
    if not file then
        mp.osd_message("Could not write clip payload", 2)
        log_line("Could not write clip payload: " .. payload_path)
        return
    end
    file:write(payload)
    file:close()

    local endpoint = api_url .. "/api/picker/process"

    mp.osd_message("Processing " .. #ranges .. " clips...", 2)
    log_line("Posting " .. #ranges .. " clip ranges to " .. endpoint)
    log_line("Payload: " .. payload)
    local result = curl_command("curl.exe", payload_path, endpoint)
    if result.status ~= 0 then
        log_line("curl.exe failed: status=" .. tostring(result.status) .. " stdout=" .. tostring(result.stdout or "") .. " stderr=" .. tostring(result.stderr or ""))
        result = curl_command("curl", payload_path, endpoint)
    end
    os.remove(payload_path)

    if result.status == 0 then
        log_line("Clip processing completed.")
        mp.osd_message("Clips created in the source folder", 3)
    else
        local detail = (result.stderr or result.stdout or ""):gsub("^%s+", ""):gsub("%s+$", "")
        if detail == "" then
            detail = "Clip processing failed"
        end
        log_line("Clip processing failed: status=" .. tostring(result.status) .. " detail=" .. detail)
        mp.osd_message(detail, 4)
    end
end

local function mouse_process()
    local mouse = mp.get_property_native("mouse-pos")
    if not mouse or not mouse.x or not mouse.y then
        return
    end
    if mouse.x >= process_button.x1 and mouse.x <= process_button.x2 and mouse.y >= process_button.y1 and mouse.y <= process_button.y2 then
        post_ranges()
    end
end

mp.add_forced_key_binding("i", "clipper-set-in", set_in)
mp.add_forced_key_binding("I", "clipper-set-in-shift", set_in)
mp.add_forced_key_binding("o", "clipper-set-out", set_out)
mp.add_forced_key_binding("O", "clipper-set-out-shift", set_out)
mp.add_forced_key_binding("p", "clipper-process", post_ranges)
mp.add_forced_key_binding("P", "clipper-process-shift", post_ranges)
mp.add_forced_key_binding("MBTN_LEFT", "clipper-process-click", mouse_process)
mp.observe_property("playback-time", "number", update_overlay)
mp.observe_property("duration", "number", update_overlay)
mp.register_event("file-loaded", update_overlay)
mp.add_periodic_timer(0.5, update_overlay)
mp.osd_message("Clipper: I sets in, O saves out, P processes clips", 4)
