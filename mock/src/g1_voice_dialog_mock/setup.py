from setuptools import setup

name = "g1_voice_dialog_mock"

setup(
    name=name,
    version="0.1.0",
    packages=[name],
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + name]),
        ("share/" + name, ["package.xml"]),
        ("share/" + name + "/launch", ["launch/mock.launch.py"]),
    ],
    install_requires=["setuptools"],
    tests_require=["pytest"],
    zip_safe=False,
    maintainer="G1 voice maintainers",
    maintainer_email="unitree@localhost.localdomain",
    description="G1 camera publisher and simulated MainLogic for VoiceDialog.",
    license="Unspecified",
    entry_points={"console_scripts": [
        "mock_cv = g1_voice_dialog_mock.mock_cv:main",
        "mock_main_logic = g1_voice_dialog_mock.mock_main_logic:main",
    ]},
)
