"""
ROS 2 stub'lari: crane_controller / can_bridge'i ROS kurulu olmadan (CI) ve rclpy.init() olmadan test etmek icin.
Sadece bu projenin kullandigi parcalar: Node (publisher/subscription/timer/client/logger/clock), mesaj tipleri.
Yayinlanan mesajlar node.published[topic] listesinde birikir; zaman node.clock_now ile elle ilerletilir.
"""
import sys
import types


class _Msg:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


def _ns():
    return types.SimpleNamespace()


class String(_Msg):
    def __init__(self, data=""):
        self.data = data


class Duration(_Msg):
    pass


class JointTrajectory(_Msg):
    def __init__(self):
        self.header = types.SimpleNamespace(frame_id="")
        self.joint_names, self.points = [], []


class JointTrajectoryPoint(_Msg):
    def __init__(self):
        self.positions, self.time_from_start = [], None


class EntityState(_Msg):
    def __init__(self):
        p = types.SimpleNamespace(x=0.0, y=0.0, z=0.0)
        o = types.SimpleNamespace(x=0.0, y=0.0, z=0.0, w=1.0)
        self.name, self.reference_frame = "", ""
        self.pose = types.SimpleNamespace(position=p, orientation=o)


class SetEntityState:
    class Request(_Msg):
        def __init__(self):
            self.state = None


class Marker(_Msg):
    SPHERE, ADD, DELETE = 2, 0, 2

    def __init__(self):
        self.header = types.SimpleNamespace(frame_id="")
        self.ns, self.id, self.type, self.action = "", 0, 0, 0
        self.pose = EntityState().pose
        self.scale = types.SimpleNamespace(x=0.0, y=0.0, z=0.0)
        self.color = types.SimpleNamespace(r=0.0, g=0.0, b=0.0, a=0.0)


class MarkerArray(_Msg):
    def __init__(self, markers=None):
        self.markers = markers or []


class _Pub:
    def __init__(self, node, topic):
        self.node, self.topic = node, topic

    def publish(self, msg):
        self.node.published.setdefault(self.topic, []).append(msg)


class _Future:
    def done(self):
        return True


class _Client:
    def __init__(self, node, name):
        self.node, self.name = node, name

    def service_is_ready(self):
        return True

    def call_async(self, req):
        self.node.service_calls.append((self.name, req))
        return _Future()


class _Logger:
    """rclpy kurali: ayni cagri yerinden (dosya + satir) farkli seviyede log -> ValueError. Gercek rclpy gibi."""

    severity_at = {}                     # rclpy gibi global: (dosya, satir) -> ilk kullanilan seviye

    def __init__(self, node):
        self.node = node

    def _log(self, level, text):
        import inspect
        f = inspect.currentframe().f_back.f_back
        site = (f.f_code.co_filename, f.f_lineno)
        if self.severity_at.setdefault(site, level) != level:
            raise ValueError("Logger severity cannot be changed between calls.")
        self.node.log.append((level, text))

    def info(self, text):
        self._log("info", text)

    def warn(self, text):
        self._log("warn", text)

    def warning(self, text):
        self._log("warn", text)

    def error(self, text):
        self._log("error", text)


class Node:
    def __init__(self, name):
        self.name = name
        self.published, self.service_calls, self.log, self.subs = {}, [], [], {}
        self.clock_now = 0.0

    def create_publisher(self, _type, topic, _qos):
        return _Pub(self, topic)

    def create_subscription(self, _type, topic, cb, _qos):
        self.subs[topic] = cb

    def create_timer(self, _period, _cb):
        return None

    def create_client(self, _type, name):
        return _Client(self, name)

    def get_logger(self):
        return _Logger(self)

    def get_clock(self):
        node = self
        return types.SimpleNamespace(now=lambda: types.SimpleNamespace(nanoseconds=int(node.clock_now * 1e9)))

    def destroy_node(self):
        pass


def install():
    """sys.modules'a stub ROS paketlerini koy (gercek rclpy olsa bile: testler ROS calistirmaz)."""
    def mod(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        sys.modules[name] = m
        return m
    mod("rclpy", init=lambda *a, **k: None, spin=lambda *a, **k: None, try_shutdown=lambda: None,
        shutdown=lambda: None)
    mod("rclpy.node", Node=Node)
    sys.modules["rclpy"].node = sys.modules["rclpy.node"]
    for pkg, sub, attrs in [("std_msgs", "msg", {"String": String}),
                            ("builtin_interfaces", "msg", {"Duration": Duration}),
                            ("gazebo_msgs", "msg", {"EntityState": EntityState}),
                            ("gazebo_msgs", "srv", {"SetEntityState": SetEntityState}),
                            ("trajectory_msgs", "msg", {"JointTrajectory": JointTrajectory,
                                                        "JointTrajectoryPoint": JointTrajectoryPoint}),
                            ("visualization_msgs", "msg", {"Marker": Marker, "MarkerArray": MarkerArray})]:
        parent = sys.modules.get(pkg) if isinstance(sys.modules.get(pkg), types.ModuleType) and \
            getattr(sys.modules.get(pkg), "__stub__", False) else mod(pkg, __stub__=True)
        child = mod(f"{pkg}.{sub}", **attrs)
        setattr(parent, sub, child)
