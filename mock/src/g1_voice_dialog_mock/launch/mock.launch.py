"""Start only the test peers. VoiceDialog has its own independent launch."""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    name = "g1_voice_dialog_mock"
    namespace = LaunchConfiguration("namespace")
    return LaunchDescription([
        DeclareLaunchArgument("namespace", default_value="/keks_test"),
        DeclareLaunchArgument("cv", default_value="true", choices=["true", "false"]),
        DeclareLaunchArgument("logic", default_value="true", choices=["true", "false"]),
        DeclareLaunchArgument("wave_duration_s", default_value="7.0"),
        Node(package=name, executable="mock_cv", namespace=namespace, output="screen",
             condition=IfCondition(LaunchConfiguration("cv"))),
        Node(package=name, executable="mock_main_logic", namespace=namespace, output="screen",
             condition=IfCondition(LaunchConfiguration("logic")),
             parameters=[{"wave_duration_s": ParameterValue(LaunchConfiguration("wave_duration_s"),
                                                           value_type=float)}]),
    ])
