from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    topics = ("cv/front/image_raw/compressed", "cv/down/image_raw/compressed")
    return LaunchDescription([
        DeclareLaunchArgument("front_topic", default_value=topics[0],
                              description="Forward camera, stamped sensor_msgs/CompressedImage"),
        DeclareLaunchArgument("down_topic", default_value=topics[1],
                              description="Downward colour camera, stamped sensor_msgs/CompressedImage"),
        DeclareLaunchArgument("enable_presentation", default_value="false", choices=["true", "false"],
                              description="Allow a local presentation to use the idle voice worker"),
        Node(
            package="g1_voice_dialog", executable="voice_dialog", output="screen",
            parameters=[{"enable_presentation": LaunchConfiguration("enable_presentation")}],
            remappings=[
                (topics[0], LaunchConfiguration("front_topic")),
                (topics[1], LaunchConfiguration("down_topic")),
            ],
        ),
    ])
