// AutoHighlights: BakkesMod plugin the renderer job drives over rcon to play a replay from one player's view.
//
// Commands (build.bat allows them over rcon):
//   autohighlights_load "<absolute path to .replay>"
//       Load the replay and pause it on its first frame with every player's car, until autohighlights_release.
//   autohighlights_view "<player key>"
//       Follow a player (a key from the status file's players) in player view, which uses that player's own
//       camera settings and ball cam. The replay controls and name tags are hidden; the scoreboard and the
//       player's boost meter stay. The view is applied again whenever the game changes it.
//   autohighlights_director
//       Let the replay's automatic director camera choose what to show, with a clean picture: no scoreboard, boost
//       meter, name tags or replay controls. The view is applied again whenever the game changes it.
//   autohighlights_speed "<factor>" ["<seconds>" "<factor>"]...
//       Play the replay at this speed, from 0.1 to 1, until autohighlights_exit. Each time of the replay's clock that
//       follows, none before the previous one, has the speed to change to once the replay gets there. A jump or another
//       autohighlights_speed cancels the changes still pending. If any value is invalid, nothing changes.
//   autohighlights_seek "<replay frame>"
//       Close the logs, pause the replay and jump to a frame, forwards or backwards, until autohighlights_release.
//   autohighlights_seek_time "<seconds>"
//       The same, to a time of the replay's clock, as replay_seconds in the status file.
//   autohighlights_release "<attempt token>" ["<end seconds>"]
//       Resume the paused replay, and start the logs. The token, 1 to 64 letters and digits, is written into the frames
//       log, so the caller can tell its own log from an older one. With an end, a time of the replay's clock, the replay
//       pauses there, or just before its last frame: a replay that has finished can't jump anymore. The logs go on.
//   autohighlights_exit
//       Leave the replay and go back to the main menu. This closes the logs.
//
// Every 0.5 s it writes bakkesmod/data/autohighlights_status.json so the renderer can follow the replay.
// load_count increases with every autohighlights_load, so a caller can tell its own result from older ones.
// speed is the replay's speed, and speed_changes how many changes of it are still pending.
// game_fps is how many frames the game drew per second over the last 0.5 s.
// replay_seconds is the replay's clock at the frame shown, or -1. It runs with the play, and skips ahead over what the
// replay doesn't have, as after each goal. A replay has no fixed number of frames per second, whatever record_fps says.
// goals lists the replay's goals as its header has them: the replay frame each was scored on, and the scorer's name and
// team. team_scores is the final score. Both are null while no replay is loaded.
//
// From autohighlights_release until autohighlights_seek or autohighlights_exit, it writes four logs in bakkesmod/data, with one row per game
// frame that starts with the unix time:
//   autohighlights_boost.csv: a header "unix_seconds,<player key>,..." with the players at the release. Then each
//       player's boost from 0 to 100, or -1 while their car is out of play: demolished (a replay hides the car until
//       it respawns), or respawning at a kickoff for a few frames.
//   autohighlights_pov.csv: the followed player's car, the ball and the camera, with the kPovLogHeader columns.
//       Locations are in Unreal units and rotations in UnrealRot (65536 per turn). on_ground and on_wall are 0 or 1,
//       and the camera's FOV is horizontal, in degrees. The car's fields are empty while it is out of play, and the
//       ball's while there is no ball in play, as after a goal.
//   autohighlights_frames.csv: a first row "attempt,<attempt token>", the header "unix_seconds,frame", then the replay
//       frame shown on each game frame.
//   autohighlights_cars.csv: the replay frame shown, the ball, and every player's car, with the kCarsLogHeader columns
//       and then the kCarsLogFields of each player, named "<player key>:<field>". Units and empty fields are as in
//       autohighlights_pov.csv. wheels is how many wheels are on anything, the ball included, and world_wheels how many
//       are on the arena. last_touch_frame is the game's own count of frames when the car last touched the ball,
//       and touches how many times the player has touched it. Each misses some touches, and some replays have no touches.

#include <bakkesmod/plugin/bakkesmodplugin.h>
#include <bakkesmod/wrappers/includes.h>
#include <bakkesmod/wrappers/GameObject/ReplayManagerWrapper.h>

#include <algorithm>
#include <cctype>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <optional>
#include <sstream>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

#define AUTOHIGHLIGHTS_VERSION "1.6.0"

namespace {

constexpr const char* kLoadCommand = "autohighlights_load";
constexpr const char* kViewCommand = "autohighlights_view";
constexpr const char* kDirectorCommand = "autohighlights_director";
constexpr const char* kSpeedCommand = "autohighlights_speed";
constexpr const char* kSeekCommand = "autohighlights_seek";
constexpr const char* kSeekTimeCommand = "autohighlights_seek_time";
constexpr const char* kReleaseCommand = "autohighlights_release";
constexpr const char* kExitCommand = "autohighlights_exit";
constexpr const char* kTickEvent = "Function Engine.GameViewportClient.Tick";
constexpr const char* kStatusFileName = "autohighlights_status.json";
constexpr const char* kBoostLogFileName = "autohighlights_boost.csv";
constexpr const char* kPovLogFileName = "autohighlights_pov.csv";
constexpr const char* kFramesLogFileName = "autohighlights_frames.csv";
constexpr const char* kCarsLogFileName = "autohighlights_cars.csv";
constexpr const char* kFramesLogHeader = "unix_seconds,frame";
constexpr size_t kMaxTokenLength = 64;
constexpr const char* kPovLogHeader =
    "unix_seconds,car_x,car_y,car_z,car_pitch,car_yaw,car_roll,car_on_ground,car_on_wall,ball_x,ball_y,ball_z,"
    "camera_x,camera_y,camera_z,camera_pitch,camera_yaw,camera_roll,camera_fov";
constexpr const char* kCarsLogHeader = "unix_seconds,frame,ball_x,ball_y,ball_z";
constexpr const char* kCarsLogFields[] = {
    "x", "y", "z", "on_wall", "wheels", "world_wheels", "dodging", "last_touch_frame", "touches",
};
constexpr int kCarFields = 8;
constexpr int kBallFields = 3;
constexpr int kCameraFields = 7;
constexpr int kOutOfPlay = -1;
constexpr const char* kPlayerCameraMode = "PlayerView";
constexpr const char* kDirectorCameraMode = "Camera_Director";
constexpr const char* kDirectorFocus = "AutoCam";
constexpr float kNormalSpeed = 1.0f;
constexpr float kMinSpeed = 0.1f;
constexpr int kSeekToleranceFrames = 5;
constexpr float kSeekToleranceSeconds = 0.25f;
constexpr int kEndMarginFrames = 3;
// The replay viewer names a followed player's focus "Player_<player key>".
constexpr const char* kPlayerFocusPrefix = "Player_";
constexpr auto kStatusInterval = std::chrono::milliseconds(500);

// What the replay viewer must show.
struct ReplayView
{
    std::string cameraMode;
    std::string focus;
    bool showMatchInfo;
};

struct SpeedChange
{
    // The time of the replay's clock it starts on.
    float fromSeconds;
    float factor;
};

// Where a jump goes: a replay frame, or a time of the replay's clock.
struct SeekTarget
{
    std::optional<int> frame;
    std::optional<float> seconds;
};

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

// Only letters and digits, so the token needs no quoting in the frames log.
bool ValidToken(const std::string& token)
{
    return !token.empty() && token.size() <= kMaxTokenLength
        && std::all_of(token.begin(), token.end(), [](char c) { return std::isalnum(static_cast<unsigned char>(c)); });
}

// The whole of `text` as a number, or nothing if it isn't one.
template <typename Number>
std::optional<Number> ParseNumber(const std::string& text)
{
    Number number{};
    const auto end = text.data() + text.size();
    const auto [parsed, error] = std::from_chars(text.data(), end, number);
    if (error != std::errc{} || parsed != end) return std::nullopt;
    return number;
}

// The text as a speed the replay can play at, or nothing if it isn't one.
std::optional<float> ParseSpeed(const std::string& text)
{
    const auto speed = ParseNumber<float>(text);
    return speed && *speed >= kMinSpeed && *speed <= kNormalSpeed ? speed : std::nullopt;
}

std::string PlayerKey(PriWrapper pri)
{
    return pri.GetUniqueIdWrapper().GetIdString();
}

// A demolished car stays in a replay, hidden until it respawns.
bool InPlay(CarWrapper car)
{
    return car && !car.GetbHidden();
}

// The player's boost from 0 to 100, as the game shows it, or kOutOfPlay.
int BoostPercent(PriWrapper pri)
{
    auto car = pri.GetCar();
    if (!InPlay(car)) return kOutOfPlay;
    auto boost = car.GetBoostComponent();
    if (!boost) return kOutOfPlay;
    return std::clamp(static_cast<int>(std::lround(boost.GetCurrentBoostAmount() * 100)), 0, 100);
}

void WriteVector(std::ostream& out, const Vector& vector)
{
    out << ',' << vector.X << ',' << vector.Y << ',' << vector.Z;
}

void WriteRotator(std::ostream& out, const Rotator& rotator)
{
    out << ',' << rotator.Pitch << ',' << rotator.Yaw << ',' << rotator.Roll;
}

void WriteEmpty(std::ostream& out, int fields)
{
    for (int i = 0; i < fields; ++i) out << ',';
}

void WriteBall(std::ostream& out, ReplayServerWrapper server)
{
    auto ball = server ? server.GetBall() : BallWrapper(0);
    if (ball && !ball.GetbHidden()) {
        WriteVector(out, ball.GetLocation());
    } else {
        WriteEmpty(out, kBallFields);
    }
}

// A CSV log in BakkesMod's data folder. The old file is deleted first, so a log that cannot be written leaves no file
// rather than another replay's.
class CsvLog
{
public:
    bool Open(const std::filesystem::path& path)
    {
        Close();
        std::error_code ec;
        std::filesystem::remove(path, ec);
        out_.open(path, std::ios::trunc | std::ios::binary);
        if (!out_) {
            Close();
            return false;
        }
        out_ << std::fixed << std::setprecision(4);
        return true;
    }

    void Close()
    {
        if (out_.is_open()) out_.close();
        out_.clear();
    }

    bool IsOpen() const { return out_.is_open(); }
    std::ostream& Out() { return out_; }

private:
    std::ofstream out_;
};

}  // namespace

class AutoHighlights : public BakkesMod::Plugin::BakkesModPlugin
{
public:
    void onLoad() override;
    void onUnload() override;

private:
    void Load(const std::string& path);
    void View(const std::string& playerKey);
    void Director();
    void Speed(const std::vector<std::string>& args);
    void ApplySpeedChanges();
    void Seek(const char* command, SeekTarget target);
    void Release(const std::string& token, const std::string& end);
    void PauseAtEnd();
    void Exit();
    void OnTick();
    void ApplyPendingHold();
    void FinishPendingSeek();
    void EnforceView();
    void ApplyView(ReplayViewerDataWrapper viewer);
    bool ViewApplied(ReplayViewerDataWrapper viewer) const;
    void SetEvent(const char* command, const std::string& event);
    void WriteStatus();
    void WriteGoals(std::ostream& json, ReplayWrapper replay);
    void StartLogs(const std::string& token);
    void WriteLogSamples();
    void WriteBoostSample(const std::vector<PriWrapper>& pris);
    void WritePovSample(const std::vector<PriWrapper>& pris, ReplayServerWrapper server);
    void WriteFrameSample(ReplayServerWrapper server);
    void OpenLog(CsvLog& log, const char* fileName);
    void WriteCarsHeader();
    void WriteCarsSample(const std::vector<PriWrapper>& pris, ReplayServerWrapper server);
    void StopLogs();
    ReplayViewerDataWrapper Viewer();
    std::vector<PriWrapper> PlayerPris();
    std::vector<ReplayPlayer> Players();

    // The players at the release, in the order of their columns in the boost and cars logs.
    std::vector<std::string> logKeys_;
    CsvLog boostLog_;
    CsvLog povLog_;
    CsvLog framesLog_;
    CsvLog carsLog_;
    int loadCount_ = 0;
    bool holdPending_ = false;
    std::optional<SeekTarget> pendingSeek_;
    const char* seekCommand_ = kSeekCommand;
    // The changes of speed still pending, in the order they happen.
    std::deque<SpeedChange> speedChanges_;
    // The time of the replay's clock to pause on.
    std::optional<float> endSeconds_;
    std::string lastEvent_ = "idle";
    std::string requestedFile_;
    std::optional<ReplayView> view_;
    // The followed player, or empty with the director camera.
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

    cvarManager->registerNotifier(kDirectorCommand, [this](std::vector<std::string>) {
        gameWrapper->Execute([this](GameWrapper*) { Director(); });
    }, "Show the replay from the automatic director camera with no HUD", PERMISSION_ALL);

    cvarManager->registerNotifier(kSpeedCommand, [this](std::vector<std::string> args) {
        gameWrapper->Execute([this, args](GameWrapper*) { Speed(args); });
    }, "Set the replay's speed, from 0.1 to 1, and when it changes: autohighlights_speed \"<factor>\" [\"<seconds>\" \"<factor>\"]...",
        PERMISSION_ALL);

    cvarManager->registerNotifier(kSeekCommand, [this](std::vector<std::string> args) {
        const std::string frame = args.size() > 1 ? args[1] : "";
        gameWrapper->Execute([this, frame](GameWrapper*) { Seek(kSeekCommand, {ParseNumber<int>(frame), std::nullopt}); });
    }, "Pause the replay on a frame: autohighlights_seek \"<replay frame>\"", PERMISSION_ALL);

    cvarManager->registerNotifier(kSeekTimeCommand, [this](std::vector<std::string> args) {
        const std::string seconds = args.size() > 1 ? args[1] : "";
        gameWrapper->Execute([this, seconds](GameWrapper*) {
            Seek(kSeekTimeCommand, {std::nullopt, ParseNumber<float>(seconds)});
        });
    }, "Pause the replay on a time of its clock: autohighlights_seek_time \"<seconds>\"", PERMISSION_ALL);

    cvarManager->registerNotifier(kReleaseCommand, [this](std::vector<std::string> args) {
        const std::string token = args.size() > 1 ? args[1] : "";
        const std::string end = args.size() > 2 ? args[2] : "";
        gameWrapper->Execute([this, token, end](GameWrapper*) { Release(token, end); });
    }, "Resume a paused replay: autohighlights_release \"<attempt token>\" [\"<end seconds>\"]", PERMISSION_ALL);

    cvarManager->registerNotifier(kExitCommand, [this](std::vector<std::string>) {
        gameWrapper->Execute([this](GameWrapper*) { Exit(); });
    }, "Leave the replay and go back to the main menu", PERMISSION_ALL);

    // A hooked event instead of a self-rescheduling SetTimeout, so unloading the plugin is clean.
    gameWrapper->HookEvent(kTickEvent, [this](std::string) { OnTick(); });
}

void AutoHighlights::onUnload()
{
    gameWrapper->UnhookEvent(kTickEvent);
    StopLogs();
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

// Private matches can have spectators, such as a referee, that the game does not flag as such: they have no team
// and never get a car.
std::vector<PriWrapper> AutoHighlights::PlayerPris()
{
    std::vector<PriWrapper> pris;
    if (!gameWrapper->IsInReplay()) return pris;
    auto server = gameWrapper->GetGameEventAsReplay();
    if (!server) return pris;
    auto all = server.GetPRIs();
    for (int i = 0; i < all.Count(); ++i) {
        auto pri = all.Get(i);
        if (pri && !pri.GetbIsSpectator() && pri.GetTeamNum() <= 1) pris.push_back(pri);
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
    pendingSeek_.reset();
    speedChanges_.clear();
    endSeconds_.reset();
    StopLogs();
    view_.reset();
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
    view_ = ReplayView{kPlayerCameraMode, kPlayerFocusPrefix + playerKey, true};
    viewReapplied_ = 0;
    ApplyView(viewer);
    SetEvent(kViewCommand, "view_requested");
}

void AutoHighlights::Director()
{
    auto viewer = Viewer();
    if (!viewer) {
        SetEvent(kDirectorCommand, "error: not in replay");
        return;
    }
    // The viewer takes any name as its camera mode, even one that doesn't exist.
    const auto modes = viewer.GetCameraModes();
    if (std::none_of(modes.begin(), modes.end(), [](const auto& mode) { return mode.name == kDirectorCameraMode; })) {
        SetEvent(kDirectorCommand, "error: no director camera");
        return;
    }
    viewKey_.clear();
    view_ = ReplayView{kDirectorCameraMode, kDirectorFocus, false};
    viewReapplied_ = 0;
    ApplyView(viewer);
    SetEvent(kDirectorCommand, "director_requested");
}

// The focus must be set before the camera mode: player view without a player focus falls back to the fly camera.
void AutoHighlights::ApplyView(ReplayViewerDataWrapper viewer)
{
    viewer.SetFocusActorString(view_->focus);
    viewer.SetCameraMode(view_->cameraMode);
    viewer.SetShowReplayHUD(0);
    viewer.SetShowPlayerNames(0);
    viewer.SetShowMatchInfoHUD(view_->showMatchInfo);
}

bool AutoHighlights::ViewApplied(ReplayViewerDataWrapper viewer) const
{
    return view_
        && viewer.GetCameraMode() == view_->cameraMode
        && viewer.GetFocusActorString() == view_->focus
        && !viewer.GetbShowReplayHUD()
        && !viewer.GetbShowPlayerNames()
        && (viewer.GetbShowMatchInfoHUD() != 0) == view_->showMatchInfo;
}

// Only re-applies when something changed it: setting the camera mode again restarts its blend.
void AutoHighlights::EnforceView()
{
    if (!view_) return;
    auto viewer = Viewer();
    if (!viewer || ViewApplied(viewer)) return;
    ApplyView(viewer);
    ++viewReapplied_;
}

// `args` are the command, the speed now, then the time and the speed of each change.
void AutoHighlights::Speed(const std::vector<std::string>& args)
{
    speedChanges_.clear();
    const auto speed = ParseSpeed(args.size() > 1 ? args[1] : "");
    if (!speed) {
        SetEvent(kSpeedCommand, "error: invalid speed");
        return;
    }
    if (args.size() % 2 != 0) {
        SetEvent(kSpeedCommand, "error: a time without its speed");
        return;
    }
    std::deque<SpeedChange> changes;
    for (size_t i = 2; i < args.size(); i += 2) {
        const auto seconds = ParseNumber<float>(args[i]);
        const auto factor = ParseSpeed(args[i + 1]);
        if (!seconds || !factor || !(*seconds >= (changes.empty() ? 0 : changes.back().fromSeconds))) {
            SetEvent(kSpeedCommand, "error: invalid change " + std::to_string(i / 2));
            return;
        }
        changes.push_back({*seconds, *factor});
    }
    auto viewer = Viewer();
    if (!viewer) {
        SetEvent(kSpeedCommand, "error: not in replay");
        return;
    }
    viewer.SetSlomo(*speed);
    speedChanges_ = std::move(changes);
    SetEvent(kSpeedCommand, "speed_requested");
}

void AutoHighlights::ApplySpeedChanges()
{
    if (speedChanges_.empty()) return;
    auto viewer = Viewer();
    auto server = viewer ? gameWrapper->GetGameEventAsReplay() : ReplayServerWrapper(0, 0, 0);
    if (!server) return;
    const float seconds = server.GetReplayTimeElapsed();
    while (!speedChanges_.empty() && seconds >= speedChanges_.front().fromSeconds) {
        viewer.SetSlomo(speedChanges_.front().factor);
        speedChanges_.pop_front();
    }
}

void AutoHighlights::Seek(const char* command, SeekTarget target)
{
    StopLogs();
    pendingSeek_.reset();
    speedChanges_.clear();
    endSeconds_.reset();
    auto viewer = Viewer();
    auto server = viewer ? gameWrapper->GetGameEventAsReplay() : ReplayServerWrapper(0, 0, 0);
    auto replay = server ? server.GetReplay() : ReplayWrapper(0);
    if (!replay) {
        SetEvent(command, "error: not in replay");
        return;
    }
    const bool validFrame = target.frame && *target.frame >= 0 && *target.frame < replay.GetNumFrames();
    const bool validTime = target.seconds && *target.seconds >= 0;
    if (!validFrame && !validTime) {
        SetEvent(command, "error: invalid target");
        return;
    }
    holdPending_ = false;
    // A paused replay never finishes the jump, so FinishPendingSeek pauses it once it has.
    viewer.SetPausedForScrub(0);
    if (validFrame) {
        server.SkipToFrame(*target.frame);
    } else {
        server.SkipToTime(*target.seconds);
    }
    pendingSeek_ = target;
    seekCommand_ = command;
    SetEvent(command, "seek_requested");
}

// The game takes some time to jump. Meanwhile there is no replay, and then no cars for a few frames.
void AutoHighlights::FinishPendingSeek()
{
    if (!pendingSeek_) return;
    auto viewer = Viewer();
    auto server = viewer ? gameWrapper->GetGameEventAsReplay() : ReplayServerWrapper(0, 0, 0);
    if (!server) return;
    const bool arrived = pendingSeek_->frame
        ? std::abs(server.GetCurrentReplayFrame() - *pendingSeek_->frame) <= kSeekToleranceFrames
        : std::abs(server.GetReplayTimeElapsed() - *pendingSeek_->seconds) <= kSeekToleranceSeconds;
    if (!arrived) return;
    const auto pris = PlayerPris();
    if (std::none_of(pris.begin(), pris.end(), [](PriWrapper pri) { return static_cast<bool>(pri.GetCar()); })) return;
    viewer.SetPausedForScrub(1);
    pendingSeek_.reset();
    SetEvent(seekCommand_, "sought");
}

void AutoHighlights::PauseAtEnd()
{
    if (!endSeconds_) return;
    auto viewer = Viewer();
    auto server = viewer ? gameWrapper->GetGameEventAsReplay() : ReplayServerWrapper(0, 0, 0);
    auto replay = server ? server.GetReplay() : ReplayWrapper(0);
    if (!replay) return;
    if (server.GetReplayTimeElapsed() < *endSeconds_
        && server.GetCurrentReplayFrame() < replay.GetNumFrames() - kEndMarginFrames) return;
    viewer.SetPausedForScrub(1);
    endSeconds_.reset();
    SetEvent(kReleaseCommand, "ended");
}

void AutoHighlights::Release(const std::string& token, const std::string& end)
{
    holdPending_ = false;
    pendingSeek_.reset();
    endSeconds_ = ParseNumber<float>(end);
    if (!end.empty() && !endSeconds_) {
        SetEvent(kReleaseCommand, "error: invalid end");
        return;
    }
    if (!ValidToken(token)) {
        SetEvent(kReleaseCommand, "error: invalid attempt token");
        return;
    }
    auto viewer = Viewer();
    if (!viewer) {
        SetEvent(kReleaseCommand, "error: not in replay");
        return;
    }
    StartLogs(token);
    viewer.SetPausedForScrub(0);
    SetEvent(kReleaseCommand, "released");
}

void AutoHighlights::Exit()
{
    holdPending_ = false;
    pendingSeek_.reset();
    speedChanges_.clear();
    endSeconds_.reset();
    StopLogs();
    view_.reset();
    viewKey_.clear();
    if (auto viewer = Viewer()) viewer.SetSlomo(kNormalSpeed);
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
    FinishPendingSeek();
    ApplySpeedChanges();
    PauseAtEnd();
    EnforceView();
    WriteLogSamples();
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
    float replaySeconds = -1;
    bool fileCorrupted = false;
    ReplayWrapper replay(0);
    if (inReplay) {
        if (auto server = gameWrapper->GetGameEventAsReplay()) {
            frame = server.GetCurrentReplayFrame();
            replaySeconds = server.GetReplayTimeElapsed();
            replay = server.GetReplay();
            if (replay) {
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
         << ", \"replay_seconds\": " << replaySeconds
         << ", \"num_frames\": " << numFrames
         << ", \"record_fps\": " << recordFps
         << ", \"file_corrupted\": " << JsonBool(fileCorrupted)
         << ", \"game_fps\": " << gameFps_;
    WriteGoals(json, replay);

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
             << ", \"speed\": " << viewer.GetSlomo()
             << ", \"speed_changes\": " << speedChanges_.size()
             << ", \"pending_skip\": " << viewer.GetPendingSkipToFrame()
             << ", \"camera_modes\": [";
        const auto modes = viewer.GetCameraModes();
        for (size_t i = 0; i < modes.size(); ++i) {
            json << (i ? ", " : "") << JsonString(modes[i].name);
        }
        json << "], \"view\": {\"player\": " << JsonString(viewKey_)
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

// A soccar replay's header lists its goals and final score. The game event only gives a replay as its base class.
void AutoHighlights::WriteGoals(std::ostream& json, ReplayWrapper replay)
{
    if (!replay) {
        json << ", \"goals\": null, \"team_scores\": null";
        return;
    }
    ReplaySoccarWrapper soccar(replay.memory_address);
    json << ", \"goals\": [";
    const auto goals = soccar.GetGoals();
    for (size_t i = 0; i < goals.size(); ++i) {
        const auto& goal = goals[i];
        json << (i ? ", " : "")
             << "{\"frame\": " << goal.frame
             << ", \"player_name\": " << JsonString(goal.player_name)
             << ", \"team\": " << JsonString(TeamName(static_cast<unsigned char>(goal.player_team))) << "}";
    }
    json << "], \"team_scores\": {\"blue\": " << soccar.GetTeam0Score()
         << ", \"orange\": " << soccar.GetTeam1Score() << "}";
}

void AutoHighlights::StartLogs(const std::string& token)
{
    StopLogs();
    for (auto pri : PlayerPris()) logKeys_.push_back(PlayerKey(pri));
    OpenLog(boostLog_, kBoostLogFileName);
    OpenLog(povLog_, kPovLogFileName);
    OpenLog(framesLog_, kFramesLogFileName);
    OpenLog(carsLog_, kCarsLogFileName);
    if (boostLog_.IsOpen()) {
        boostLog_.Out() << "unix_seconds";
        for (const auto& key : logKeys_) boostLog_.Out() << ',' << key;
        boostLog_.Out() << '\n';
    }
    if (povLog_.IsOpen()) povLog_.Out() << kPovLogHeader << '\n';
    if (framesLog_.IsOpen()) framesLog_.Out() << "attempt," << token << '\n' << kFramesLogHeader << '\n';
    if (carsLog_.IsOpen()) WriteCarsHeader();
}

void AutoHighlights::OpenLog(CsvLog& log, const char* fileName)
{
    const auto path = gameWrapper->GetDataFolder() / fileName;
    if (!log.Open(path)) cvarManager->log("Could not write " + path.string());
}

void AutoHighlights::WriteCarsHeader()
{
    auto& out = carsLog_.Out();
    out << kCarsLogHeader;
    for (const auto& key : logKeys_) {
        for (const auto* field : kCarsLogFields) out << ',' << key << ':' << field;
    }
    out << '\n';
}

void AutoHighlights::WriteLogSamples()
{
    if (!boostLog_.IsOpen() && !povLog_.IsOpen() && !framesLog_.IsOpen() && !carsLog_.IsOpen()) return;
    const auto pris = PlayerPris();
    auto server = gameWrapper->IsInReplay() ? gameWrapper->GetGameEventAsReplay() : ReplayServerWrapper(0, 0, 0);
    WriteBoostSample(pris);
    WritePovSample(pris, server);
    WriteFrameSample(server);
    WriteCarsSample(pris, server);
}

void AutoHighlights::WriteBoostSample(const std::vector<PriWrapper>& pris)
{
    if (!boostLog_.IsOpen()) return;
    auto& out = boostLog_.Out();
    out << UnixTimeSeconds();
    for (const auto& key : logKeys_) {
        const auto pri = std::find_if(pris.begin(), pris.end(), [&](PriWrapper p) { return PlayerKey(p) == key; });
        out << ',' << (pri == pris.end() ? kOutOfPlay : BoostPercent(*pri));
    }
    out << '\n';
}

void AutoHighlights::WritePovSample(const std::vector<PriWrapper>& pris, ReplayServerWrapper server)
{
    if (!povLog_.IsOpen()) return;
    auto& out = povLog_.Out();
    out << UnixTimeSeconds();

    CarWrapper car(0);
    for (auto pri : pris) {
        if (PlayerKey(pri) == viewKey_) {
            car = pri.GetCar();
            break;
        }
    }
    if (InPlay(car)) {
        WriteVector(out, car.GetLocation());
        WriteRotator(out, car.GetRotation());
        out << ',' << (car.IsOnGround() ? 1 : 0) << ',' << (car.IsOnWall() ? 1 : 0);
    } else {
        WriteEmpty(out, kCarFields);
    }

    WriteBall(out, server);

    if (auto camera = gameWrapper->GetCamera()) {
        const POV pov = camera.GetPOV();
        WriteVector(out, pov.location);
        WriteRotator(out, pov.rotation);
        out << ',' << pov.FOV;
    } else {
        WriteEmpty(out, kCameraFields);
    }
    out << '\n';
}

// No row without a replay: the frame it would hold does not exist.
void AutoHighlights::WriteFrameSample(ReplayServerWrapper server)
{
    if (!framesLog_.IsOpen() || !server) return;
    framesLog_.Out() << UnixTimeSeconds() << ',' << server.GetCurrentReplayFrame() << '\n';
}

void AutoHighlights::WriteCarsSample(const std::vector<PriWrapper>& pris, ReplayServerWrapper server)
{
    if (!carsLog_.IsOpen() || !server) return;
    auto& out = carsLog_.Out();
    out << UnixTimeSeconds() << ',' << server.GetCurrentReplayFrame();
    WriteBall(out, server);
    for (const auto& key : logKeys_) {
        const auto pri = std::find_if(pris.begin(), pris.end(), [&](PriWrapper p) { return PlayerKey(p) == key; });
        auto car = pri == pris.end() ? CarWrapper(0) : PriWrapper(*pri).GetCar();
        if (!InPlay(car)) {
            WriteEmpty(out, static_cast<int>(std::size(kCarsLogFields)));
            continue;
        }
        auto dodge = car.GetDodgeComponent();
        WriteVector(out, car.GetLocation());
        out << ',' << (car.IsOnWall() ? 1 : 0)
            << ',' << car.GetNumWheelContacts() << ',' << car.GetNumWheelWorldContacts()
            << ',' << (dodge && dodge.GetbActive() ? 1 : 0) << ',' << car.GetLastBallTouchFrame()
            << ',' << PriWrapper(*pri).GetBallTouches();
    }
    out << '\n';
}

void AutoHighlights::StopLogs()
{
    boostLog_.Close();
    povLog_.Close();
    framesLog_.Close();
    carsLog_.Close();
    logKeys_.clear();
}
