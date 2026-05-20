import gymnasium as gym
import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import SubprocVecEnv, DummyVecEnv, VecNormalize
from stable_baselines3.common.callbacks import BaseCallback, CheckpointCallback, CallbackList
from stable_baselines3.common.monitor import Monitor
from typing import Callable

def linear_schedule(initial_value: float, final_value: float) -> Callable[[float], float]:
    """
    Linear learning rate schedule.
    :param initial_value: Initial learning rate.
    :param final_value: Final learning rate.
    :return: schedule that computes current learning rate depending on remaining progress
    """
    def func(progress_remaining: float) -> float:
        """
        Progress will decrease from 1 (beginning) to 0.
        """
        return progress_remaining * (initial_value - final_value) + final_value
    return func

class FaultTolerantHumanoidWrapper(gym.Wrapper):
    """
    Custom Gym Wrapper for Humanoid-v4 to simulate hardware failures (joint locking).
    """
    def __init__(self, env):
        super().__init__(env)
        self.stage = 1
        
        # Humanoid-v4 has a 17-dimensional continuous action space
        self.action_dim = self.env.action_space.shape[0]
        
        # 1. Hardware Health Vector (State Awareness)
        # 1.0 means healthy, 0.0 means locked/failed.
        self.health_vector = np.ones(self.action_dim, dtype=np.float32)
        
        # Append the 17-dim Health Vector AND 17-dim Previous Action to the observation space
        obs_space = self.env.observation_space
        act_low = self.env.action_space.low
        act_high = self.env.action_space.high
        low = np.concatenate([obs_space.low, np.zeros(self.action_dim, dtype=np.float32), act_low]).astype(np.float32)
        high = np.concatenate([obs_space.high, np.ones(self.action_dim, dtype=np.float32), act_high]).astype(np.float32)
        self.observation_space = gym.spaces.Box(low=low, high=high, dtype=np.float32)
        
        # Joint indices 3 to 10 in Humanoid typically correspond to hips and knees.
        # right_hip_x (3), right_hip_z (4), right_hip_y (5), right_knee (6)
        # left_hip_x (7), left_hip_z (8), left_hip_y (9), left_knee (10)
        self.leg_joint_indices = [3, 4, 5, 6, 7, 8, 9, 10]
        
        self.step_count = 0
        self.shock_step = -1
        self.locked_joints_this_episode = []
        
        # Store original physics parameters for Domain Randomization
        self.original_mass = self.env.unwrapped.model.body_mass.copy()
        self.original_friction = self.env.unwrapped.model.geom_friction.copy()
        
        self.prev_action = np.zeros(self.action_dim, dtype=np.float32)
        
        # Track global environment steps for annealing
        self.global_env_steps = 0
    def set_curriculum_stage(self, stage: int):
        """ Dynamically set the curriculum stage. """
        self.stage = stage

    def _get_obs(self, obs):
        """ Appends the health vector and previous action to the base observation. """
        return np.concatenate([obs, self.health_vector, self.prev_action])

    def reset(self, **kwargs):
        obs, info = self.env.reset(**kwargs)
        self.step_count = 0
        self.health_vector = np.ones(self.action_dim, dtype=np.float32)
        self.locked_joints_this_episode = []
        
        # Domain Randomization (Sim-to-Real Robustness)
        # Scale mass by a random factor between 0.95 and 1.05
        mass_factor = np.random.uniform(0.95, 1.05, size=self.original_mass.shape)
        self.env.unwrapped.model.body_mass[:] = self.original_mass * mass_factor
        
        # Scale friction by a random factor between 0.95 and 1.05
        friction_factor = np.random.uniform(0.95, 1.05, size=self.original_friction.shape)
        self.env.unwrapped.model.geom_friction[:] = self.original_friction * friction_factor
        
        self.prev_action = np.zeros(self.action_dim, dtype=np.float32)
        
        # Apply logic based on the curriculum stage
        if self.stage == 1:
            # Stage 1: Normal Mastering - all healthy
            pass
            
        elif self.stage == 2:
            # Stage 2: Static Failure - Randomly lock 1 or 2 joints at reset
            num_locked = np.random.choice([1, 2])
            self.locked_joints_this_episode = np.random.choice(self.leg_joint_indices, num_locked, replace=False)
            self.shock_step = 0 # Triggers immediately at the start of the episode
            
        elif self.stage == 3:
            # Stage 3: Dynamic Shock - Start normal, sudden failure mid-episode
            self.shock_step = np.random.randint(100, 501)
            num_locked = np.random.choice([1, 2])
            self.locked_joints_this_episode = np.random.choice(self.leg_joint_indices, num_locked, replace=False)
            
        return self._get_obs(obs), info

    def step(self, action):
        self.step_count += 1
        self.global_env_steps += 1
        
        # Progressive Hardware Degradation Logic
        if self.stage in [2, 3]:
            if self.step_count >= self.shock_step:
                steps_since_shock = self.step_count - self.shock_step
                
                # Degrade to 0.5 (50% action suppression) for 50 steps before fully locking to 0.0
                if steps_since_shock < 50:
                    current_health = 0.5
                else:
                    current_health = 0.0
                    
                for j in self.locked_joints_this_episode:
                    self.health_vector[j] = current_health
                
        # 2. Action Masking Gate (Physical Restriction)
        # Action is multiplied element-wise by the binary Health Vector.
        # This overrides commands for locked joints (Health = 0) to exactly 0.0.
        masked_action = action * self.health_vector
        
        obs, reward, terminated, truncated, info = self.env.step(masked_action)
        
        # Cap the maximum forward reward to prioritize stability over speed (cap at ~1.5 m/s)
        # Humanoid-v4 usually provides 'reward_linvel' (or 'forward_reward' in some older versions)
        forward_reward = info.get('reward_linvel', info.get('forward_reward', 0.0))
        speed_cap_reward = 1.875 # 1.5 m/s * 1.25 reward scaling factor
        if forward_reward > speed_cap_reward:
            # Subtract the excess reward to remove the incentive for sprinting
            reward -= (forward_reward - speed_cap_reward)
        
        # 3. Reward Shaping: Compensation Survival Bonus
        # If the agent is damaged (a joint is locked) and the episode hasn't terminated (the agent hasn't fallen),
        # apply a +3.0 reward. This offsets the extreme control penalty (ctrl_cost) incurred by
        # healthy limbs generating massive torque to overcompensate for the dead limb.
        if any(h < 1.0 for h in self.health_vector) and not terminated:
            reward += 3.0
            info["compensation_bonus"] = 3.0
        else:
            info["compensation_bonus"] = 0.0
            
        # Penalty Annealing (Warm-up) Logic
        # 0 to 10M: weight 0.0. 10M to 25M: linearly increase to 1.0. >25M: weight 1.0.
        if self.global_env_steps < 10_000_000:
            penalty_weight = 0.0
        elif self.global_env_steps < 25_000_000:
            penalty_weight = (self.global_env_steps - 10_000_000) / 15_000_000
        else:
            penalty_weight = 1.0
        info["penalty_weight"] = penalty_weight
        
        # 4. Torso Stability Penalty (Force arm swinging)
        # In Humanoid-v4, root angular velocities are at indices 25, 26, 27
        torso_ang_vel = obs[25:28]
            
        # Tune down raw penalty scale (e.g. 0.05 instead of 0.1) and apply weight
        raw_torso_penalty = 0.05 * np.linalg.norm(torso_ang_vel)
        torso_penalty = raw_torso_penalty * penalty_weight
        reward -= torso_penalty
        info["torso_penalty"] = torso_penalty
        
        # 5. Action Smoothing / Wear Reduction
        # Penalize rapid changes in action to prevent actuator wear
        # Tune down raw penalty scale (e.g. 0.025 instead of 0.05) and apply weight
        raw_smoothing_penalty = 0.025 * np.sum(np.square(action - self.prev_action))
        smoothing_penalty = raw_smoothing_penalty * penalty_weight
        reward -= smoothing_penalty
        info["smoothing_penalty"] = smoothing_penalty
        
        self.prev_action = action.copy()
            
        return self._get_obs(obs), reward, terminated, truncated, info
class MetricsLoggerCallback(BaseCallback):
    """
    Stable-Baselines3 Callback to log custom biomechanical metrics to TensorBoard.
    """
    def __init__(self, verbose=0):
        super().__init__(verbose)
        
    def _on_step(self) -> bool:
        # Extract the list of info dictionaries from all active environments
        infos = self.locals.get("infos", [])
        
        if len(infos) > 0:
            # Safely extract metrics if they exist in the info dict
            torso_penalties = [info.get("torso_penalty", 0.0) for info in infos if "torso_penalty" in info]
            smoothing_penalties = [info.get("smoothing_penalty", 0.0) for info in infos if "smoothing_penalty" in info]
            compensation_bonuses = [info.get("compensation_bonus", 0.0) for info in infos if "compensation_bonus" in info]
            penalty_weights = [info.get("penalty_weight", 0.0) for info in infos if "penalty_weight" in info]
            
            # Log the mean of the metrics to TensorBoard under the 'custom_metrics' category
            if torso_penalties:
                self.logger.record("custom_metrics/torso_penalty", np.mean(torso_penalties))
            if smoothing_penalties:
                self.logger.record("custom_metrics/smoothing_penalty", np.mean(smoothing_penalties))
            if compensation_bonuses:
                self.logger.record("custom_metrics/compensation_bonus", np.mean(compensation_bonuses))
            if penalty_weights:
                self.logger.record("custom_metrics/penalty_weight", np.mean(penalty_weights))
            
        return True



class ResilienceCallback(BaseCallback):
    """
    Stable-Baselines3 Callback to handle Phase 2: Resilience Fine-Tuning.
    """
    def __init__(self, total_timesteps, verbose=0):
        super().__init__(verbose)
        self.phase2_total_timesteps = total_timesteps
        self.current_stage = 2
        self.start_timesteps = 0
        
    def _on_training_start(self):
        # Record the starting timestep (important since reset_num_timesteps=False)
        self.start_timesteps = self.num_timesteps

    def _on_step(self) -> bool:
        # Calculate completion percentage of Phase 2
        current_phase_timesteps = self.num_timesteps - self.start_timesteps
        progress = current_phase_timesteps / self.phase2_total_timesteps
        
        # Determine the correct stage: first 50% is Stage 2, remaining is Stage 3
        new_stage = 2 if progress < 0.50 else 3
            
        # Update and broadcast new stage to environments if changed
        if new_stage != self.current_stage:
            self.current_stage = new_stage
            if self.verbose > 0:
                print(f"--- Transitioning to Curriculum Stage {self.current_stage} at Phase 2 step {current_phase_timesteps} ---")
            
            # Use env_method to call the wrapper method across all vectorized environments
            self.training_env.env_method("set_curriculum_stage", self.current_stage)
            
        return True

def make_env(rank, z_range=(0.5, 2.0)):
    """ Utility to build environments for Vectorized instances """
    def _init():
        # Using Humanoid-v4 with dynamic z-height termination rules
        env = gym.make("Humanoid-v4", healthy_z_range=z_range)
        
        # Wrap with our custom hardware fault simulator
        env = FaultTolerantHumanoidWrapper(env)
        
        # Monitor automatically logs episode reward and survival time (length) to Tensorboard
        env = Monitor(env)
        return env
    return _init

def create_vec_env(num_envs, load_path=None, training=True, z_range=(0.5, 2.0)):
    """ 
    Helper to create and wrap the vectorized environment with VecNormalize.
    Handles both fresh initialization and loading of existing normalization stats.
    """
    unwrapped_vec_env = SubprocVecEnv([make_env(i, z_range=z_range) for i in range(num_envs)])
    
    if load_path is not None:
        # Load existing normalization stats
        vec_env = VecNormalize.load(load_path, unwrapped_vec_env)
        # For testing/inference, we disable reward normalization and updating
        if not training:
            vec_env.training = False
            vec_env.norm_reward = False
    else:
        # Humanoid-v4 benefits greatly from VecNormalize to stabilize training
        # of its high-dimensional observation and reward spaces. Extreme outliers
        # are clipped to prevent gradient destabilization.
        vec_env = VecNormalize(
            unwrapped_vec_env,
            norm_obs=True,
            norm_reward=True,
            clip_obs=10.,
            clip_reward=10.
        )
    return vec_env

if __name__ == "__main__":
    import os
    # Hyperparameters
    TOTAL_TIMESTEPS_PHASE_1 = 50_000_000
    TOTAL_TIMESTEPS_PHASE_2 = 25_000_000
    NUM_ENVS = 4 # Change to 1 and use DummyVecEnv if encountering multiprocessing issues
    
    print("Initializing Environments...")
    # 1. Initialize custom environment wrapped in SubprocVecEnv and VecNormalize for Distributed PPO
    # Phase 1: STRICT upright walking. Any crawling/knee-walking causes immediate termination.
    vec_env = create_vec_env(NUM_ENVS, z_range=(1.0, 2.0))
    
    print("=== PHASE 1: Foundation Training (Healthy State Only) ===")
    # Force all envs into Stage 1 permanently for this phase
    vec_env.env_method("set_curriculum_stage", 1)
    
    # 2. Initialize the PPO model with optimized hyperparameters
    model = PPO(
        policy="MlpPolicy",
        env=vec_env,
        n_steps=2048,
        batch_size=512, # Increased batch size for more stable gradient estimates
        learning_rate=linear_schedule(5e-5, 1e-6), # Linear decay schedule
        ent_coef=0.01,
        use_sde=True,          # Enable gSDE for smooth mechanical exploration
        sde_sample_freq=4,     # Sample gSDE noise every 4 steps
        verbose=1,
        tensorboard_log=os.path.expanduser("~/tensorboard_logs/cybernetic_resilience/"),
        policy_kwargs=dict(net_arch=[512, 512]) # Expanded Network Capacity
    )
    
    # Initialize the CheckpointCallback
    checkpoint_callback = CheckpointCallback(
        save_freq=125000, # 500,000 / 4 (NUM_ENVS)
        save_path="./models/checkpoints/",
        name_prefix="ppo_humanoid"
    )
    
    # Initialize Custom Metrics Logger Callback
    metrics_callback = MetricsLoggerCallback()
    
    # Bundle callbacks for Phase 1
    phase1_callbacks = CallbackList([checkpoint_callback, metrics_callback])
    
    # Train the Model for Phase 1
    model.learn(
        total_timesteps=TOTAL_TIMESTEPS_PHASE_1,
        callback=phase1_callbacks,
        tb_log_name="PPO_Phase1_Healthy"
    )
    
    # Save the baseline model
    model.save("ppo_humanoid_healthy_baseline")
    # Save the normalization stats
    vec_env.save("vec_normalize_phase1.pkl")
    print("Phase 1 Complete. Healthy Baseline Model and Normalization Stats Saved!")
    
    print("\n=== PHASE 2: Resilience Fine-Tuning (Curriculum Stage 2 & 3) ===")
    
    # Close previous env to simulate a fresh start
    vec_env.close()
    
    # Re-create and Load the normalization stats for fine-tuning
    # Phase 2: RELAXED z-height limit. Allows compensatory behaviors (crawling, hand-support).
    vec_env = create_vec_env(NUM_ENVS, load_path="vec_normalize_phase1.pkl", training=True, z_range=(0.5, 2.0))
    
    # 3. Load the saved model, attaching the current vec_env
    # We pass the learning_rate schedule via custom_objects so it correctly decays again in Phase 2
    # Use a lower starting LR (1e-5) to preserve Phase 1 weights while adapting to joint failures
    custom_objects = {
        "learning_rate": linear_schedule(1e-5, 1e-6),
        "use_sde": True,
        "sde_sample_freq": 4
    }
    model = PPO.load("ppo_humanoid_healthy_baseline", env=vec_env, custom_objects=custom_objects)
    
    # Force all envs into Stage 2 to start Phase 2
    vec_env.env_method("set_curriculum_stage", 2)
    
    # Initialize Custom Resilience Callback
    resilience_callback = ResilienceCallback(total_timesteps=TOTAL_TIMESTEPS_PHASE_2, verbose=1)
    
    # Bundle the existing curriculum callback, the CheckpointCallback, and the metrics callback
    callback_list = CallbackList([checkpoint_callback, resilience_callback, metrics_callback])
    
    print("Starting Phase 2 PPO Training Pipeline...")
    # 4. Train the Model for Phase 2
    model.learn(
        total_timesteps=TOTAL_TIMESTEPS_PHASE_2,
        callback=callback_list,
        tb_log_name="PPO_Phase2_Resilience",
        reset_num_timesteps=False
    )
    
    # Save the final resilient model
    model.save("ppo_cybernetic_resilience_final")
    # Save the updated normalization stats
    vec_env.save("vec_normalize_final.pkl")
    print("Phase 2 Complete. Final Resilient Model and Normalization Stats Saved!")
    
    vec_env.close()
    
    # --- Example Inference / Evaluation logic ---
    # To evaluate the trained model, you must load the saved normalization stats and 
    # set training=False to disable reward normalization and observation updates.
    #
    # print("\n=== Testing / Inference ===")
    # eval_env = create_vec_env(1, load_path="vec_normalize_final.pkl", training=False)
    # model = PPO.load("ppo_cybernetic_resilience_final")
    # obs = eval_env.reset()
    # for _ in range(1000):
    #     action, _states = model.predict(obs, deterministic=True)
    #     obs, rewards, dones, info = eval_env.step(action)
    # eval_env.close()
