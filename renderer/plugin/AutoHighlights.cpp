// AutoHighlights: BakkesMod plugin the renderer job drives over rcon to play a replay from one player's view.
//
// Commands (build.bat allows them over rcon):
//   autohighlights_load "<absolute path to .replay>"
//       Load the replay and pause it on its first frame with every player's car, until autohighlights_release.
//   autohighlights_view "<player key>"
//       Follow a player (a key from the status file's players) in player view, which uses that player's own
//       camera settings and ball cam. The replay controls and name tags are hidden; the scoreboard and the
//       player's boost meter stay. The view is applied again whenever the game changes it.
//   autohighlights_release
//       Resume the paused replay, and start the boost log.
//   autohighlights_exit
//       Leave the replay and go back to the main menu. This closes the boost log.
//
// Every 0.5 s it writes bakkesmod/data/autohighlights_status.json so the renderer can follow the replay.
// load_count increases with every autohighlights_load, so a caller can tell its own result from older ones.
// game_fps is how many frames the game drew per second over the last 0.5 s.
//
// From autohighlights_release until autohighlights_exit, it writes bakkesmod/data/autohighlights_boost.csv: a header
// "seconds,<player key>,..." with the players at the release, then one row per game frame. A row has the wall-clock
// seconds since the release, then each player's boost from 0 to 100, or -1 while they have no car (demolished).

#include <bakkesmod/plugin/bakkesmodplugin.h>
#include <bakkesmod/wrappers/includes.h>
#include <bakkesmod/wrappers/GameObject/ReplayManagerWrapper.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <string>
#include <system_error>
#include <vector>

#define AUTOHIGHLIGHTS_VERSION "1.2.0"

namespace {

constexpr const char* kLoadCommand = "autohighlights_load";
constexpr const char* kViewCommand = "autohighlights_view";
constexpr const char* kReleaseCommand = "autohighlights_release";
constexpr const char* kExitCommand = "autohighlights_exit";
constexpr const char* kTickEvent = "Function Engine.GameViewportClient.Tick";
constexpr const char* kStatusFileName = "autohighlights_status.json";
constexpr const char* kBoostLogFileName = "autohighlights_boost.csv";
constexpr int kNoCar = -1;
constexpr const char* kPlayerCameraMode = "PlayerView";
// The replay viewer names a followed player's focus "Player_<player key>".
constexpr const char* kPlayerFocusPrefix = "Player_";
constexpr auto kStatusInterval = std::chrono::milliseconds(500);

struct ReplayPlayer
{
    std::string key;
    std::string name;
    std::string team;
    std::string platform;
    std::string uid;
    std::string epicId;
    bool hasCar;
};

std::string JsonString(const std::string& value)
{
    std::string out = "\"";
    for (const char c : value) {
        const auto byte = static_cast<unsigned char>(c);
        if (c == '"' || c == '\\') {
            out += '\\';
            out += c;
        } else if (byte < 0x20) {
            char escaped[7];
            std::snprintf(escaped, sizeof(escaped), "\\u%04x", byte);
            out += escaped;
        } else {
            out += c;
        }
    }
    return out + "\"";
}

const char* JsonBool(bool value)
{
    return value ? "true" : "false";
}

double UnixTimeSeconds()
{
    using namespace std::chrono;
    return duration<double>(system_clock::now().time_since_epoch()).count();
}

// Platform names as ballchasing.com spells them.
std::string PlatformName(OnlinePlatform platform)
{
    switch (platform) {
    case OnlinePlatform_Steam: return "steam";
    case OnlinePlatform_Epic: return "epic";
    case OnlinePlatform_PS4: return "ps4";
    case OnlinePlatform_Dingo: return "xbox";
    case OnlinePlatform_NNX:
    case OnlinePlatform_OldNNX: return "switch";
    default: return "unknown";
    }
}

std::string TeamName(unsigned char teamNum)
{
    switch (teamNum) {
    case 0: return "blue";
    case 1: return "orange";
    default: return "none";
    }
}

std::string PlayerKey(PriWrapper pri)
{
    return pri.GetUniqueIdWrapper().GetIdString();
}

// The player's boost from 0 to 100, as the game shows it, or kNoCar.
int BoostPercent(PriWrapper pri)
{
    auto car = pri.GetCar();
    if (!car) return kNoCar;
    auto boost = car.GetBoostComponent();
    if (!boost) return kNoCar;
    return std::clamp(static_cast<int>(std::lround(boost.GetCurrentBoostAmount() * 100)), 0, 100);
}

}  // namespace

class AutoHighlights : public BakkesMod::Plugin::BakkesModPlugin
{
public:
    void onLoad() override;
    void onUnload() override;

private:
    void Load(const std::string& path);
    void View(const std::string& playerKey);
    void Release();
    void Exit();
    void OnTick();
    void ApplyPendingHold();
    void EnforceView();
    void ApplyView(ReplayViewerDataWrapper viewer);
    bool ViewApplied(ReplayViewerDataWrapper viewer) const;
    void SetEvent(const char* command, const std::string& event);
    void WriteStatus();
    void StartBoostLog();
    void WriteBoostSample();
    void StopBoostLog();
    ReplayViewerDataWrapper Viewer();
    std::vector<PriWrapper> PlayerPris();
    std::vector<ReplayPlayer> Players();

    std::ofstream boostLog_;
    std::vector<std::string> boostLogKeys_;
    std::chrono::steady_clock::time_point boostLogStart_{};
    int loadCount_ = 0;
    bool holdPending_ = false;
    std::string lastEvent_ = "idle";
    std::string requestedFile_;
    std::string viewKey_;
    int viewReapplied_ = 0;
    int ticks_ = 0;
    double gameFps_ = 0;
    std::chrono::steady_clock::time_point lastStatusWrite_{};
};

BAKKESMOD_PLUGIN(AutoHighlights, "Replay player for rocketleague-autohighlights", AUTOHIGHLIGHTS_VERSION, PLUGINTYPE_REPLAY)

void AutoHighlights::onLoad()
{
    // rcon commands may arrive off the game thread; game state is only touched on it.
    cvarManager->registerNotifier(kLoadCommand, [this](std::vector<std::string> args) {
        const std::string path = args.size() > 1 ? args[1] : "";
        gameWrapper->Execute([this, path](GameWrapper*) { Load(path); });
    }, "Load a replay paused on its first frame: autohighlights_load \"<absolute path>\"", PERMISSION_ALL);

    cvarManager->registerNotifier(kViewCommand, [this](std::vector<std::string> args) {
        const std::string key = args.size() > 1 ? args[1] : "";
        gameWrapper->Execute([this, key](GameWrapper*) { View(key); });
    }, "Follow a player in player view with a minimal HUD: autohighlights_view \"<player key>\"", PERMISSION_ALL);

    cvarManager->registerNotifier(kReleaseCommand, [this](std::vector<std::string>) {
        gameWrapper->Execute([this](GameWrapper*) { Release(); });
    }, "Resume a replay paused by autohighlights_load", PERMISSION_ALL);

    cvarManager->registerNotifier(kExitCommand, [this](std::vector<std::string>) {
        gameWrapper->Execute([this](GameWrapper*) { Exit(); });
    }, "Leave the replay and go back to the main menu", PERMISSION_ALL);

    // A hooked event instead of a self-rescheduling SetTimeout, so unloading the plugin is clean.
    gameWrapper->HookEvent(kTickEvent, [this](std::string) { OnTick(); });
}

void AutoHighlights::onUnload()
{
    gameWrapper->UnhookEvent(kTickEvent);
    StopBoostLog();
}

ReplayViewerDataWrapper AutoHighlights::Viewer()
{
    if (!gameWrapper->IsInReplay()) return ReplayViewerDataWrapper(0);
    auto controller = gameWrapper->GetPlayerController();
    if (!controller) return ReplayViewerDataWrapper(0);
    auto hud = controller.GetSpectatorHud();
    if (!hud) return ReplayViewerDataWrapper(0);
    return hud.GetViewerData();
}

std::vector<PriWrapper> AutoHighlights::PlayerPris()
{
    std::vector<PriWrapper> pris;
    if (!gameWrapper->IsInReplay()) return pris;
    auto server = gameWrapper->GetGameEventAsReplay();
    if (!server) return pris;
    auto all = server.GetPRIs();
    for (int i = 0; i < all.Count(); ++i) {
        auto pri = all.Get(i);
        if (pri && !pri.GetbIsSpectator()) pris.push_back(pri);
    }
    return pris;
}

std::vector<ReplayPlayer> AutoHighlights::Players()
{
    std::vector<ReplayPlayer> players;
    for (auto pri : PlayerPris()) {
        const auto id = pri.GetUniqueIdWrapper();
        auto name = pri.GetPlayerName();
        players.push_back({
            id.GetIdString(),
            name.IsNull() ? "" : name.ToString(),
            TeamName(pri.GetTeamNum()),
            PlatformName(id.GetPlatform()),
            std::to_string(id.GetUID()),
            id.GetEpicAccountID(),
            static_cast<bool>(pri.GetCar()),
        });
    }
    return players;
}

void AutoHighlights::SetEvent(const char* command, const std::string& event)
{
    lastEvent_ = event;
    cvarManager->log(std::string(command) + ": " + event);
    WriteStatus();
}

void AutoHighlights::Load(const std::string& path)
{
    ++loadCount_;
    requestedFile_ = path;
    holdPending_ = false;
    StopBoostLog();
    viewKey_.clear();
    viewReapplied_ = 0;
    std::error_code ec;
    if (path.empty()) {
        SetEvent(kLoadCommand, "error: missing path");
    } else if (!std::filesystem::is_regular_file(path, ec)) {
        SetEvent(kLoadCommand, "error: file not found");
    } else if (auto replayManager = gameWrapper->GetReplayManagerWrapper(); !replayManager) {
        SetEvent(kLoadCommand, "error: replay manager unavailable");
    } else {
        holdPending_ = true;
        replayManager.PlayReplayFile(path);
        SetEvent(kLoadCommand, "load_requested");
    }
}

// The viewer and the cars only exist a few frames after the replay starts, so the hold is
// retried every tick until both are there. Holding earlier would freeze the replay without cars.
void AutoHighlights::ApplyPendingHold()
{
    if (!holdPending_) return;
    auto viewer = Viewer();
    if (!viewer) return;
    const auto pris = PlayerPris();
    if (pris.empty()) return;
    for (auto pri : pris) {
        if (!pri.GetCar()) return;
    }
    viewer.SetPausedForScrub(1);
    holdPending_ = false;
    SetEvent(kLoadCommand, "held");
}

void AutoHighlights::View(const std::string& playerKey)
{
    auto viewer = Viewer();
    if (!viewer) {
        SetEvent(kViewCommand, "error: not in replay");
        return;
    }
    const auto pris = PlayerPris();
    const bool found = std::any_of(pris.begin(), pris.end(), [&](PriWrapper pri) { return PlayerKey(pri) == playerKey; });
    if (!found) {
        SetEvent(kViewCommand, "error: player not found");
        return;
    }
    viewKey_ = playerKey;
    viewReapplied_ = 0;
    ApplyView(viewer);
    SetEvent(kViewCommand, "view_requested");
}

// The focus must be set before the camera mode: player view without a player focus falls back to the fly camera.
void AutoHighlights::ApplyView(ReplayViewerDataWrapper viewer)
{
    viewer.SetFocusActorString(kPlayerFocusPrefix + viewKey_);
    viewer.SetCameraMode(kPlayerCameraMode);
    viewer.SetShowReplayHUD(0);
    viewer.SetShowPlayerNames(0);
    viewer.SetShowMatchInfoHUD(1);
}

bool AutoHighlights::ViewApplied(ReplayViewerDataWrapper viewer) const
{
    return !viewKey_.empty()
        && viewer.GetCameraMode() == kPlayerCameraMode
        && viewer.GetFocusActorString() == kPlayerFocusPrefix + viewKey_
        && !viewer.GetbShowReplayHUD()
        && !viewer.GetbShowPlayerNames()
        && viewer.GetbShowMatchInfoHUD();
}

// Only re-applies when something changed it: setting the camera mode again restarts its blend.
void AutoHighlights::EnforceView()
{
    if (viewKey_.empty()) return;
    auto viewer = Viewer();
    if (!viewer || ViewApplied(viewer)) return;
    ApplyView(viewer);
    ++viewReapplied_;
}

void AutoHighlights::Release()
{
    holdPending_ = false;
    auto viewer = Viewer();
    if (!viewer) {
        SetEvent(kReleaseCommand, "error: not in replay");
        return;
    }
    StartBoostLog();
    viewer.SetPausedForScrub(0);
    SetEvent(kReleaseCommand, "released");
}

void AutoHighlights::Exit()
{
    holdPending_ = false;
    StopBoostLog();
    viewKey_.clear();
    if (!gameWrapper->IsInReplay()) {
        SetEvent(kExitCommand, "exited");
        return;
    }
    gameWrapper->ExecuteUnrealCommand("disconnect");
    SetEvent(kExitCommand, "exit_requested");
}

void AutoHighlights::OnTick()
{
    ApplyPendingHold();
    EnforceView();
    WriteBoostSample();
    ++ticks_;
    const auto now = std::chrono::steady_clock::now();
    const auto elapsed = now - lastStatusWrite_;
    if (elapsed < kStatusInterval) return;
    // The game ticks once per frame it draws.
    gameFps_ = ticks_ / std::chrono::duration<double>(elapsed).count();
    ticks_ = 0;
    lastStatusWrite_ = now;
    WriteStatus();
}

void AutoHighlights::WriteStatus()
{
    const bool inReplay = gameWrapper->IsInReplay();
    int frame = -1;
    int numFrames = -1;
    float recordFps = 0;
    bool fileCorrupted = false;
    if (inReplay) {
        if (auto server = gameWrapper->GetGameEventAsReplay()) {
            frame = server.GetCurrentReplayFrame();
            if (auto replay = server.GetReplay()) {
                numFrames = replay.GetNumFrames();
                recordFps = replay.GetRecordFPS();
                fileCorrupted = replay.GetbFileCorrupted() != 0;
            }
        }
    }

    std::ostringstream json;
    json << std::fixed
         << "{\"version\": " << JsonString(AUTOHIGHLIGHTS_VERSION)
         << ", \"time\": " << UnixTimeSeconds()
         << ", \"load_count\": " << loadCount_
         << ", \"last_event\": " << JsonString(lastEvent_)
         << ", \"requested_file\": " << JsonString(requestedFile_)
         << ", \"in_replay\": " << JsonBool(inReplay)
         << ", \"frame\": " << frame
         << ", \"num_frames\": " << numFrames
         << ", \"record_fps\": " << recordFps
         << ", \"file_corrupted\": " << JsonBool(fileCorrupted)
         << ", \"game_fps\": " << gameFps_;

    json << ", \"players\": [";
    const auto players = Players();
    for (size_t i = 0; i < players.size(); ++i) {
        const auto& p = players[i];
        json << (i ? ", " : "")
             << "{\"key\": " << JsonString(p.key)
             << ", \"name\": " << JsonString(p.name)
             << ", \"team\": " << JsonString(p.team)
             << ", \"platform\": " << JsonString(p.platform)
             << ", \"uid\": " << JsonString(p.uid)
             << ", \"epic_id\": " << JsonString(p.epicId)
             << ", \"has_car\": " << JsonBool(p.hasCar) << "}";
    }
    json << "]";

    if (auto viewer = Viewer()) {
        json << ", \"paused\": " << JsonBool(viewer.GetbPausedForScrub() != 0)
             << ", \"view\": {\"player\": " << JsonString(viewKey_)
             << ", \"camera_mode\": " << JsonString(viewer.GetCameraMode())
             << ", \"focus\": " << JsonString(viewer.GetFocusActorString())
             << ", \"ok\": " << JsonBool(ViewApplied(viewer))
             << ", \"reapplied\": " << viewReapplied_ << "}";
    } else {
        json << ", \"paused\": false, \"view\": null";
    }
    json << "}";

    // Write then rename, so readers never see a half-written file.
    const auto statusPath = gameWrapper->GetDataFolder() / kStatusFileName;
    auto tempPath = statusPath;
    tempPath += ".tmp";
    {
        std::ofstream out(tempPath, std::ios::trunc | std::ios::binary);
        if (!out) return;
        out << json.str();
    }
    std::error_code ec;
    std::filesystem::rename(tempPath, statusPath, ec);
}

// The old log is deleted first, so a log that cannot be written leaves no file rather than another replay's.
void AutoHighlights::StartBoostLog()
{
    StopBoostLog();
    const auto path = gameWrapper->GetDataFolder() / kBoostLogFileName;
    std::error_code ec;
    std::filesystem::remove(path, ec);
    boostLog_.open(path, std::ios::trunc | std::ios::binary);
    if (!boostLog_) {
        cvarManager->log("Could not write " + path.string());
        StopBoostLog();
        return;
    }
    boostLog_ << std::fixed << std::setprecision(4) << "seconds";
    for (auto pri : PlayerPris()) {
        boostLogKeys_.push_back(PlayerKey(pri));
        boostLog_ << ',' << boostLogKeys_.back();
    }
    boostLog_ << '\n';
    boostLogStart_ = std::chrono::steady_clock::now();
}

void AutoHighlights::WriteBoostSample()
{
    if (!boostLog_.is_open()) return;
    const auto pris = PlayerPris();
    boostLog_ << std::chrono::duration<double>(std::chrono::steady_clock::now() - boostLogStart_).count();
    for (const auto& key : boostLogKeys_) {
        const auto pri = std::find_if(pris.begin(), pris.end(), [&](PriWrapper p) { return PlayerKey(p) == key; });
        boostLog_ << ',' << (pri == pris.end() ? kNoCar : BoostPercent(*pri));
    }
    boostLog_ << '\n';
}

void AutoHighlights::StopBoostLog()
{
    if (boostLog_.is_open()) boostLog_.close();
    boostLog_.clear();
    boostLogKeys_.clear();
}
