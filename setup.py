import os
from glob import glob
from setuptools import find_packages, setup

package_name = 'french_door_butler'

setup(
    name=package_name,
    version='0.1.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'config'),
            glob('config/*.yaml')),
        (os.path.join('share', package_name, 'launch'),
            glob('launch/*.launch.py')),
        (os.path.join('share', package_name, 'maps'),
            [p for p in glob('maps/*') if os.path.isfile(p)]),
        (os.path.join('share', package_name, 'models', 'fdr_delivery_bot'),
            [p for p in glob('models/fdr_delivery_bot/*') if os.path.isfile(p)]),
        (os.path.join('share', package_name, 'urdf'),
            glob('urdf/*.urdf')),
        (os.path.join('share', package_name, 'dashboard'),
            [p for p in glob('dashboard/dist/*') if os.path.isfile(p)]),
        (os.path.join('share', package_name, 'dashboard', 'assets'),
            [p for p in glob('dashboard/dist/assets/*') if os.path.isfile(p)]),
        (os.path.join('share', package_name, 'worlds'),
            glob('worlds/*.world')),
    ],
    install_requires=['setuptools', 'PyYAML'],
    zip_safe=True,
    maintainer='madesh',
    maintainer_email='madesh@example.com',
    description='ROS 2 Humble butler delivery state, queue management, and Nav2 orchestration package for french_door_ws.',
    license='Apache-2.0',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'butler_orchestrator_node = french_door_butler.butler_orchestrator_node:main',
            'butler_web_bridge = french_door_butler.butler_web_bridge:main',
            'scenario_runner = french_door_butler.scenario_runner:main',
            'status_monitor = french_door_butler.status_monitor:main',
        ],
    },
)
