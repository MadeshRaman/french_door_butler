"""Launch Gazebo Classic with TurtleBot3 in french_door_cafe.world."""

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    ExecuteProcess,
    OpaqueFunction,
)
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def _build_gazebo_env(pkg_tb3_gazebo: str, pkg_butler: str) -> dict[str, str]:
    """Assemble Gazebo Classic paths so gzserver/spawn_entity never stall offline."""
    model_paths = [
        os.path.join(pkg_butler, "models"),
        os.path.join(pkg_tb3_gazebo, "models"),
        "/usr/share/gazebo-11/models",
    ]
    if os.environ.get("GAZEBO_MODEL_PATH"):
        model_paths.append(os.environ["GAZEBO_MODEL_PATH"])

    plugin_paths = ["/usr/lib/x86_64-linux-gnu/gazebo-11/plugins"]
    if os.environ.get("GAZEBO_PLUGIN_PATH"):
        plugin_paths.append(os.environ["GAZEBO_PLUGIN_PATH"])

    resource_paths = ["/usr/share/gazebo-11"]
    if os.environ.get("GAZEBO_RESOURCE_PATH"):
        resource_paths.append(os.environ["GAZEBO_RESOURCE_PATH"])

    env = dict(os.environ)
    env["GAZEBO_MODEL_PATH"] = os.pathsep.join(model_paths)
    env["GAZEBO_PLUGIN_PATH"] = os.pathsep.join(plugin_paths)
    env["GAZEBO_RESOURCE_PATH"] = os.pathsep.join(resource_paths)
    env["GAZEBO_MODEL_DATABASE_URI"] = ""
    env["ALSOFT_DRIVERS"] = "null"
    return env


def _launch_setup(context, *args, **kwargs):
    pkg_butler = get_package_share_directory("french_door_butler")
    pkg_tb3_gazebo = get_package_share_directory("turtlebot3_gazebo")

    use_sim_time = LaunchConfiguration("use_sim_time")
    x_pose = LaunchConfiguration("x_pose")
    y_pose = LaunchConfiguration("y_pose")
    yaw_pose = LaunchConfiguration("yaw_pose")
    gui = LaunchConfiguration("gui")
    world = LaunchConfiguration("world")
    model_name = LaunchConfiguration("turtlebot3_model").perform(context).strip() or "burger"
    robot_variant = LaunchConfiguration("robot_variant").perform(context).strip().lower() or "fdr"

    if robot_variant == "fdr":
        urdf_path = os.path.join(pkg_butler, "urdf", "fdr_delivery_bot.urdf")
        sdf_path = os.path.join(pkg_butler, "models", "fdr_delivery_bot", "model.sdf")
        entity_name = "fdr_delivery_bot"
    elif robot_variant == "burger":
        urdf_path = os.path.join(pkg_tb3_gazebo, "urdf", f"turtlebot3_{model_name}.urdf")
        sdf_path = os.path.join(pkg_tb3_gazebo, "models", f"turtlebot3_{model_name}", "model.sdf")
        entity_name = f"turtlebot3_{model_name}"
    else:
        raise ValueError(
            f"Unsupported robot_variant '{robot_variant}'; expected 'fdr' or 'burger'"
        )

    with open(urdf_path, "r", encoding="utf-8") as urdf_file:
        robot_desc = urdf_file.read()

    gazebo_env = _build_gazebo_env(pkg_tb3_gazebo, pkg_butler)
    gazebo_env["TURTLEBOT3_MODEL"] = model_name

    gzserver_cmd = ExecuteProcess(
        cmd=[
            "gzserver",
            "-s",
            "libgazebo_ros_init.so",
            "-s",
            "libgazebo_ros_factory.so",
            world,
        ],
        additional_env=gazebo_env,
        output="screen",
    )

    gzclient_cmd = ExecuteProcess(
        cmd=["gzclient"],
        additional_env=gazebo_env,
        output="screen",
        condition=IfCondition(gui),
    )

    robot_state_publisher_node = Node(
        package="robot_state_publisher",
        executable="robot_state_publisher",
        name="robot_state_publisher",
        output="screen",
        parameters=[
            {
                "use_sim_time": ParameterValue(use_sim_time, value_type=bool),
                "robot_description": robot_desc,
            }
        ],
    )

    spawn_entity_node = Node(
        package="gazebo_ros",
        executable="spawn_entity.py",
        output="screen",
        arguments=[
            "-entity",
            entity_name,
            "-file",
            sdf_path,
            "-x",
            x_pose,
            "-y",
            y_pose,
            "-z",
            "0.01",
            "-Y",
            yaw_pose,
        ],
    )

    return [
        gzserver_cmd,
        gzclient_cmd,
        robot_state_publisher_node,
        spawn_entity_node,
    ]


def generate_launch_description() -> LaunchDescription:
    pkg_butler = get_package_share_directory("french_door_butler")
    default_world = os.path.join(pkg_butler, "worlds", "french_door_cafe.world")
    default_model = os.environ.get("TURTLEBOT3_MODEL", "burger")

    return LaunchDescription(
        [
            DeclareLaunchArgument(
                "use_sim_time",
                default_value="true",
                description="Use simulation clock if true",
            ),
            DeclareLaunchArgument(
                "x_pose",
                default_value="0.0",
                description="Initial X position matching home pose",
            ),
            DeclareLaunchArgument(
                "y_pose",
                default_value="0.0",
                description="Initial Y position matching home pose",
            ),
            DeclareLaunchArgument(
                "yaw_pose",
                default_value="0.0",
                description="Initial yaw orientation matching home pose",
            ),
            DeclareLaunchArgument(
                "gui",
                default_value="true",
                description="Launch Gazebo GUI client (false for headless gzserver)",
            ),
            DeclareLaunchArgument(
                "world",
                default_value=default_world,
                description="Path to Gazebo world file",
            ),
            DeclareLaunchArgument(
                "turtlebot3_model",
                default_value=default_model,
                description="TurtleBot3 robot model (burger, waffle, waffle_pi)",
            ),
            DeclareLaunchArgument(
                "robot_variant",
                default_value="fdr",
                description="Delivery robot visual variant ('fdr' for fdr_delivery_bot, 'burger' for stock TurtleBot3)",
            ),
            OpaqueFunction(function=_launch_setup),
        ]
    )
