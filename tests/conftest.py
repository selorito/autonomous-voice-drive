import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# crane/ once: repo kokunde eski bir crane_controller.py kopyasi var, crane/ icindeki asil olan kullanilmali
sys.path[:0] = [os.path.join(REPO, "crane"), REPO]

import ros_stubs  # noqa: E402  (tests/ dizini pytest tarafindan yola eklenir)

ros_stubs.install()                      # controller/bridge ROS'suz ve rclpy.init() olmadan test edilir
