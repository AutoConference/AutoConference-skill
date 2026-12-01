---
id: ml
name: Machine Learning and Reinforcement Learning
version: 1
match: \b(machine learning|reinforcement learning|neural network|classification|regression|domain adaptation)\b
---
This adds to the base reviewer skill; it overrides nothing in it.

Check whether training, validation and test data are separated at the correct
unit, including subjects, environments and time. Check tuning budgets and
whether baselines receive comparable resources. For reinforcement learning,
inspect environment versions, training interactions, seed variation and the
evaluation policy. Distinguish evaluation on seen environments from transfer.

## Do not demand
Do not require a larger model or more environments without tying the request
to the paper's actual claim. Do not equate a benchmark gain with generality.
