"""
record_all_scenarios.py
─────────────────────────────────────────────
錄製三個場景的影片：
  1. 健康行走（Stage 1）
  2. 靜態關節失效（Stage 2）
  3. 動態衝擊（Stage 3）

最終輸出：
  videos/scenario_1_healthy.mp4
  videos/scenario_2_static_failure.mp4
  videos/scenario_3_dynamic_shock.mp4
  videos/combined_all_scenarios.mp4  (三段合併)
"""

import os, sys
import numpy as np
import gymnasium as gym
import imageio
import cv2

sys.path.insert(0, os.path.dirname(__file__))
from cybernetic_resilience import FaultTolerantHumanoidWrapper
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv, VecNormalize

BASE = os.path.dirname(os.path.abspath(__file__))
VIDEO_DIR = os.path.join(BASE, "videos")
os.makedirs(VIDEO_DIR, exist_ok=True)

FPS = 30
MAX_STEPS = 1000

# ─── Scenario definitions ────────────────────────────────────────────────────
SCENARIOS = [
    {
        "name"       : "scenario_1_healthy",
        "title"      : "Stage 1: Healthy Walking",
        "title_zh"   : "健康狀態行走",
        "stage"      : 1,
        "z_range"    : (1.0, 2.0),
        "norm_path"  : os.path.join(BASE, "vec_normalize_phase1.pkl"),
        "color"      : (80, 200, 80),   # green
    },
    {
        "name"       : "scenario_2_static_failure",
        "title"      : "Stage 2: Static Joint Failure",
        "title_zh"   : "靜態關節鎖死（初始故障）",
        "stage"      : 2,
        "z_range"    : (0.5, 2.0),
        "norm_path"  : os.path.join(BASE, "vec_normalize_final.pkl"),
        "color"      : (80, 80, 220),   # blue-red (BGR)
    },
    {
        "name"       : "scenario_3_dynamic_shock",
        "title"      : "Stage 3: Dynamic Mid-Episode Shock",
        "title_zh"   : "動態衝擊（行走中突發失效）",
        "stage"      : 3,
        "z_range"    : (0.5, 2.0),
        "norm_path"  : os.path.join(BASE, "vec_normalize_final.pkl"),
        "color"      : (0, 120, 255),   # orange
    },
]

# ─── Overlay helper ─────────────────────────────────────────────────────────
def add_overlay(frame, title, title_zh, step, ep_len, color, is_done=False):
    """Add title and step counter overlay to a frame."""
    img = frame.copy()
    h, w = img.shape[:2]

    # Semi-transparent banner at top
    overlay = img.copy()
    cv2.rectangle(overlay, (0, 0), (w, 72), (20, 20, 20), -1)
    img = cv2.addWeighted(overlay, 0.6, img, 0.4, 0)

    # Title texts
    cv2.putText(img, title,    (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.75, color, 2,  cv2.LINE_AA)
    cv2.putText(img, title_zh, (12, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (220, 220, 220), 1, cv2.LINE_AA)

    # Step counter (bottom-right)
    step_txt = f"Step: {step:4d} / {MAX_STEPS}"
    cv2.putText(img, step_txt, (w-190, h-14), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)

    if is_done and step < MAX_STEPS:
        cv2.putText(img, "FELL", (w//2-40, h//2), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (50, 50, 255), 4, cv2.LINE_AA)

    # Survival bar (bottom)
    bar_w = int(w * step / MAX_STEPS)
    cv2.rectangle(img, (0, h-8), (w, h),       (40, 40, 40),  -1)
    cv2.rectangle(img, (0, h-8), (bar_w, h),   color,          -1)

    return img

# ─── Record one scenario ─────────────────────────────────────────────────────
def record_scenario(sc, model):
    print(f"\n[Recording] {sc['title']} ...")

    frames = []

    def make_env():
        env = gym.make("Humanoid-v4", render_mode="rgb_array",
                       healthy_z_range=sc["z_range"])
        env = FaultTolerantHumanoidWrapper(env)
        env.set_curriculum_stage(sc["stage"])
        return env

    raw_env   = make_env()
    venv      = DummyVecEnv([lambda: raw_env])
    vec_env   = VecNormalize.load(sc["norm_path"], venv)
    vec_env.training   = False
    vec_env.norm_reward = False

    # Swap model's env for this vec_env
    model.set_env(vec_env)

    obs  = vec_env.reset()
    done = False
    step = 0

    while step < MAX_STEPS:
        action, _ = model.predict(obs, deterministic=True)
        obs, _, dones, _ = vec_env.step(action)
        done = dones[0]
        step += 1

        # Grab frame from the underlying raw_env
        frame = raw_env.render()
        if frame is None:
            continue
        frame = np.array(frame, dtype=np.uint8)
        frame = add_overlay(frame, sc["title"], sc["title_zh"],
                            step, step, sc["color"], is_done=done)
        frames.append(frame)

        if done:
            # Show "FELL" for 30 more frames
            for _ in range(30):
                f2 = add_overlay(frame.copy(), sc["title"], sc["title_zh"],
                                 step, step, sc["color"], is_done=True)
                frames.append(f2)
            break

    vec_env.close()

    out_path = os.path.join(VIDEO_DIR, sc["name"] + ".mp4")
    imageio.mimsave(out_path, frames, fps=FPS, macro_block_size=None)
    print(f"  Saved: {out_path}  ({len(frames)} frames, survived {step} steps)")
    return frames, step

# ─── Main ────────────────────────────────────────────────────────────────────
def main():
    print("=" * 55)
    print("  Cybernetic Resilience — Video Recording")
    print("=" * 55)

    # Load model once (env will be swapped per scenario)
    print("\nLoading final model...")
    # Load with a dummy env first; we'll swap per scenario
    def _dummy():
        e = gym.make("Humanoid-v4", render_mode="rgb_array", healthy_z_range=(0.5,2.0))
        return FaultTolerantHumanoidWrapper(e)
    venv_dummy  = DummyVecEnv([_dummy])
    vec_dummy   = VecNormalize.load(SCENARIOS[0]["norm_path"], venv_dummy)
    vec_dummy.training = False
    model = PPO.load(os.path.join(BASE, "ppo_cybernetic_resilience_final"), env=vec_dummy)
    vec_dummy.close()

    all_frames = []
    results = {}

    for sc in SCENARIOS:
        frames, survived = record_scenario(sc, model)
        all_frames.extend(frames)
        results[sc["name"]] = survived

        # Add 1-second separator between clips
        if sc != SCENARIOS[-1]:
            sep = np.zeros_like(frames[-1])
            h, w = sep.shape[:2]
            cv2.putText(sep, "───────", (w//2-60, h//2),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.2, (100,100,100), 2, cv2.LINE_AA)
            all_frames.extend([sep] * FPS)

    # Save combined video
    combined_path = os.path.join(VIDEO_DIR, "combined_all_scenarios.mp4")
    imageio.mimsave(combined_path, all_frames, fps=FPS, macro_block_size=None)

    print("\n" + "=" * 55)
    print("  Recording Complete!")
    print("=" * 55)
    for sc in SCENARIOS:
        n = sc["name"]
        pct = results[n] / MAX_STEPS * 100
        print(f"  {sc['title']:40s}: {results[n]:4d} steps ({pct:.0f}%)")
    print(f"\n  Combined video → {combined_path}")

if __name__ == "__main__":
    main()
