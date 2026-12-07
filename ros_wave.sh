#!/usr/bin/env bash
# Isolate Humble and its DDS libraries from the voice process's Python SDK.
set -e
unset PYTHONPATH LD_LIBRARY_PATH CYCLONEDDS_HOME AMENT_PREFIX_PATH COLCON_PREFIX_PATH
source /opt/ros/humble/setup.bash >&2
source "$HOME/unitree_ros2/setup.sh" >&2
export ROS_DOMAIN_ID=0 ROS_LOCALHOST_ONLY=0
export CYCLONEDDS_URI='<CycloneDDS><Domain><General><Interfaces><NetworkInterface name="eth0"/></Interfaces></General></Domain></CycloneDDS>'
exec /usr/bin/python3 "$(dirname -- "$0")/ros_wave.py"
