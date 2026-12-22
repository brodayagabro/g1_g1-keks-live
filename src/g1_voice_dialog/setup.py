from setuptools import setup

name = "g1_voice_dialog"

setup(
    name=name,
    version="0.1.0",
    packages=[name],
    package_data={name: ["sounds/*.wav"]},
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + name]),
        ("share/" + name, ["package.xml"]),
        ("share/" + name + "/launch", ["launch/voice_dialog.launch.py"]),
    ],
    install_requires=["setuptools"],
    tests_require=["pytest"],
    zip_safe=False,
    maintainer="G1 voice maintainers",
    maintainer_email="unitree@localhost.localdomain",
    description="Keks streaming voice dialogue on Unitree G1.",
    license="Unspecified",
    entry_points={"console_scripts": [
        "voice_dialog = g1_voice_dialog.node:main",
        "presentation_node = g1_voice_dialog.presentation_node:main",
    ]},
)
