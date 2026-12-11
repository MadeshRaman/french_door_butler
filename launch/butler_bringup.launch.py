"""Launch Gazebo simulation, Nav2 stack, and butler_orchestrator_node."""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description() -> LaunchDescription:
    pkg_butler = get_package_share_directory("french_door_butler")
    pkg_nav2_bringup = get_package_share_directory("nav2_bringup")

    default_map = os.path.join(pkg_butler, "maps", "cafe_map.yaml")
    default_butler_params = os.path.join(pkg_butler, "config", "butler_params.yaml")
    default_nav2_params = os.path.join(pkg_butler, "config", "nav2_butler_params.yaml")

    use_sim_time = LaunchConfiguration("use_sim_time")
    autostart = LaunchConfiguration("autostart")
    map_yaml = LaunchConfiguration("map")
    nav2_params_file = LaunchConfiguration("nav2_params_file")
    butler_params_file = LaunchConfiguration("butler_params_file")
    use_rviz = LaunchConfiguration("use_rviz")
    launch_sim = LaunchConfiguration("launch_sim")
    gui = LaunchConfiguration("gui")
    robot_variant = LaunchConfiguration("robot_variant")
    require_confirmation = LaunchConfiguration("require_confirmation")
    launch_dashboard = LaunchConfiguration("launch_dashboard")
    dashboard_port = LaunchConfiguration("dashboard_port")

    return LaunchDescription(
        [
            DeclareLaunchArgument(
                "use_sim_time",
                default_value="true",
                description="Use simulation clock if true",
            ),
            DeclareLaunchArgument(
                "autostart",
                default_value="true",
                description="Automatically start Nav2 lifecycle nodes",
            ),
            DeclareLaunchArgument(
                "map",
                default_value=default_map,
                description="Full path to occupancy grid map YAML",
            ),
            DeclareLaunchArgument(
                "nav2_params_file",
                default_value=default_nav2_params,
                description="Full path to Nav2 parameters YAML",
            ),
            DeclareLaunchArgument(
                "butler_params_file",
                default_value=default_butler_params,
                description="Full path to french_door_butler parameters YAML",
            ),
            DeclareLaunchArgument(
                "use_rviz",
                default_value="false",
                description="Launch Nav2 RViz visualization",
            ),
            DeclareLaunchArgument(
                "launch_sim",
                default_value="true",
                description="Launch Gazebo simulation via butler_sim.launch.py",
            ),
            DeclareLaunchArgument(
                "gui",
                default_value="true",
                description="Show Gazebo GUI when launch_sim is true",
            ),
            DeclareLaunchArgument(
                "robot_variant",
                default_value="fdr",
                description="Delivery robot visual variant ('fdr' or 'burger')",
            ),
            DeclareLaunchArgument(
                "require_confirmation",
                default_value="false",
                description="Require explicit kitchen/table confirmation (false for Scenario 1)",
            ),
            DeclareLaunchArgument(
                "launch_dashboard",
                default_value="true",
                description="Launch butler_web_bridge + React Operations Dashboard",
            ),
            DeclareLaunchArgument(
                "dashboard_port",
                default_value="8080",
                description="HTTP/WebSocket port for butler_web_bridge",
            ),
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(
                    os.path.join(pkg_butler, "launch", "butler_sim.launch.py")
                ),
                launch_arguments={
                    "use_sim_time": use_sim_time,
                    "gui": gui,
                    "robot_variant": robot_variant,
                }.items(),
                condition=IfCondition(launch_sim),
            ),
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(
                    os.path.join(pkg_nav2_bringup, "launch", "bringup_launch.py")
                ),
                launch_arguments={
                    "map": map_yaml,
                    "use_sim_time": use_sim_time,
                    "params_file": nav2_params_file,
                    "autostart": autostart,
                }.items(),
            ),
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(
                    os.path.join(pkg_nav2_bringup, "launch", "rviz_launch.py")
                ),
                launch_arguments={"use_sim_time": use_sim_time}.items(),
                condition=IfCondition(use_rviz),
            ),
            Node(
                package="french_door_butler",
                executable="butler_orchestrator_node",
                name="butler_orchestrator",
                output="screen",
                parameters=[
                    butler_params_file,
                    {
                        "use_sim_time": ParameterValue(use_sim_time, value_type=bool),
                        "require_confirmation": ParameterValue(
                            require_confirmation, value_type=bool
                        ),
                    },
                ],
            ),
            Node(
                package="french_door_butler",
                executable="butler_web_bridge",
                name="butler_web_bridge",
                output="screen",
                arguments=[
                    "--port",
                    dashboard_port,
                    "--params-file",
                    butler_params_file,
                ],
                condition=IfCondition(launch_dashboard),
            ),
        ]
    )
