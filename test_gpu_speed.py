import time
import os
import gymnasium as gym
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import SubprocVecEnv, VecNormalize
from stable_baselines3.common.monitor import Monitor

def make_env(rank):
    def _init():
        env = gym.make("Humanoid-v4", healthy_z_range=(1.0, 2.0))
        env = Monitor(env)
        return env
    return _init

def main():
    num_envs = 16
    print(f"Creating VecEnv with {num_envs} environments...")
    unwrapped_vec_env = SubprocVecEnv([make_env(i) for i in range(num_envs)])
    vec_env = VecNormalize(unwrapped_vec_env, norm_obs=True, norm_reward=True)
    
    print("Initializing PPO model on GPU...")
    model = PPO(
        policy="MlpPolicy",
        env=vec_env,
        n_steps=2048,
        batch_size=512,
        learning_rate=3e-4,
        verbose=1,
        device="cuda"
    )
    
    start_time = time.time()
    steps = 1_000_000
    print(f"Training for {steps} steps to measure speed...")
    model.learn(total_timesteps=steps)
    end_time = time.time()
    
    duration = end_time - start_time
    steps_per_sec = steps / duration
    print(f"Training finished in {duration:.2f} seconds.")
    print(f"Speed: {steps_per_sec:.2f} steps/second.")
    
    vec_env.close()

if __name__ == "__main__":
    main()
