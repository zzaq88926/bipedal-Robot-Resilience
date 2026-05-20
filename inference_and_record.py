import os
import gymnasium as gym
from gymnasium.wrappers import RecordVideo
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv, VecNormalize
from cybernetic_resilience import FaultTolerantHumanoidWrapper

def main():
    print("Setting up the environment for recording...")
    # 1. Environment Setup for Recording
    # Create the base environment with render_mode for recording and relaxed z-height
    base_env = gym.make("Humanoid-v4", render_mode="rgb_array", healthy_z_range=(0.5, 2.0))
    
    # Wrap with our custom hardware fault simulator
    fault_env = FaultTolerantHumanoidWrapper(base_env)
    
    # Initialize it in Stage 3: Dynamic Shock to capture sudden failure and recovery
    fault_env.set_curriculum_stage(3)
    
    # Wrap the environment to record video. We record the first episode.
    video_folder = "./videos/"
    video_env = RecordVideo(
        fault_env, 
        video_folder=video_folder, 
        episode_trigger=lambda x: x == 0,
        name_prefix="cybernetic_resilience"
    )
    
    # 2. VecNormalize Loading (CRITICAL)
    # Wrap the video environment in a DummyVecEnv
    venv = DummyVecEnv([lambda: video_env])
    
    # Load the normalization statistics
    vec_normalize_path = "vec_normalize_final.pkl"
    if not os.path.exists(vec_normalize_path):
        raise FileNotFoundError(f"Could not find {vec_normalize_path}. Please ensure Phase 2 training completed.")
        
    vec_env = VecNormalize.load(vec_normalize_path, venv)
    
    # Crucial: Disable training and reward normalization during evaluation
    vec_env.training = False
    vec_env.norm_reward = False
    
    # 3. Inference Loop
    model_path = "ppo_cybernetic_resilience_final"
    print(f"Loading the final model from {model_path}...")
    model = PPO.load(model_path, env=vec_env)
    
    print("Starting inference loop...")
    obs = vec_env.reset()
    
    # Run a simulation loop for at least 1000 steps
    # VecEnv will automatically reset if the episode terminates
    for step in range(1000):
        action, _states = model.predict(obs, deterministic=True)
        obs, reward, done, info = vec_env.step(action)
        
        if done[0]:
            print(f"Episode terminated at step {step}.")
            # Break early if we only want to record the first episode and it terminates
            break

    # Clean up to ensure the video file is properly closed and saved
    vec_env.close()
    
    print(f"Inference complete! Video saved in: {os.path.abspath(video_folder)}")

if __name__ == "__main__":
    main()
