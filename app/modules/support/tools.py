"""Only the backend supplies an authorized snapshot to the read-only tools."""
import re

from app.modules.support.facts import Facts
from app.modules.tracking.service import TERMINAL

DESCRIPTIONS = {
    "get_status": "Current order stage.",
    "get_rider": "Whether a rider is assigned and whether a recent location is available.",
    "get_eta": "Measured remaining travel estimate or why it is unavailable.",
    "get_delay": "Current stage timing and evidence for a possible delay.",
}


def status(f):
    text = {
        "PLACED": "Your order has been placed.",
        "ACCEPTED": "The restaurant has accepted your order.",
        "READY": "Your order is ready for pickup.",
        "PICKED_UP": "The rider has picked up your order.",
        "DELIVERED": "Your order has been delivered.",
        "CANCELLED": "Your order has been cancelled.",
    }[f.status]
    return {"status": f.status, "sentence": text}


def rider(f):
    text = {
        "fresh": "A rider is assigned and a recent location report is available.",
        "stale": "A rider is assigned, but the last location report is stale.",
        "unavailable": "A rider is assigned, but their location is unavailable.",
        "not_applicable": ("Tracking has ended." if f.status in TERMINAL
                           else "No rider is currently assigned."),
    }[f.location]
    return {"assigned": f.assigned, "location": f.location, "sentence": text}


def eta(f):
    if f.eta_seconds is None:
        text = "A reliable travel estimate is unavailable."
    else:
        text = (f"Estimated remaining travel time is {f.eta_seconds} seconds at the measured "
                "speed, excluding traffic, preparation and other stops.")
    return {"seconds": f.eta_seconds, "reason": f.eta_reason, "sentence": text}


def delay(f):
    d = f.delay
    if f.status in TERMINAL:
        text = "There is no active delivery to assess."
    elif d.classification == "insufficient_evidence":
        text = "There is not enough evidence to assess a delay."
    elif d.classification == "no_confirmed_delay":
        text = "There is no confirmed delay at this stage."
    else:
        stage = {
            "preparation": "The restaurant accepted the order",
            "assignment": "The order became ready and is still awaiting a rider",
            "pickup": "The rider was assigned and pickup is still pending",
            "delivery": "The rider picked up the order",
        }[d.stage]
        text = (f"{stage}. This stage has lasted {d.elapsed_seconds} seconds, reaching the "
                f"{d.threshold_seconds}-second review threshold.")
        if not d.last_attempt_no_slot:
            text += " The cause is unconfirmed."
    if d.last_attempt_no_slot:
        text += " The last assignment attempt found no eligible rider slot."
    return {**d.model_dump(), "sentence": text}


TOOLS = {"get_status": status, "get_rider": rider, "get_eta": eta, "get_delay": delay}


TOPICS = {
    "get_status": "get_status", "preparation": "get_status", "pickup": "get_status",
    "cancellation": "get_status", "delivery": "get_status", "get_rider": "get_rider",
    "movement": "get_rider", "get_eta": "get_eta", "get_delay": "get_delay",
}

DOMAIN = set("""
order food meal dinner lunch package parcel status update progress restaurant accepted placed ready
preparing prepared preparation cooking delivery delivered deliver delivering rider driver courier
assigned assignment pickup picked location tracking track dispatched dispatch arrival arrive arrives
coming estimate eta delay delays delayed late overdue stuck cancelled canceled cancel fresh stale
moving moved movement collected kitchen shipped takeaway arrived
""".split())
WORDS = DOMAIN | set("""
where when why what which how who is are has have do did does will can could would should might
may my me the a an it this that to with for still yet already not never no now before after
any please tell give show explain about long happening happened pick up on way waiting
minute minutes hour hours time expected remaining distance taking slow available started start
until till just soon much longer finally maybe possibly unsure stopped again been being in at working
out from off left leave reached gone far away here there hasn haven isn wasn didn doesn won
""".split())
TYPOS = {"ordr": "order", "oder": "order", "rder": "rider", "delievery": "delivery",
         "delivry": "delivery", "laet": "late", "delyed": "delayed",
         "prepairing": "preparing", "assignd": "assigned", "wheres": "where"}


def safe_question(question):
    text = question.lower().replace("’", "'")
    text = re.sub(r"\S*(?:@|://)\S*|\bbearer\s+\S+", " ", text)
    text = re.sub(r"\b(has|have|is|was|did|does|do|could|would|should|ca)n'?t\b", r"\1 not", text)
    text = re.sub(r"\bca not\b", "can not", text)
    text = re.sub(r"\bwon'?t\b", "will not", text)
    text = re.sub(r"\b(can)not\b", r"\1 not", text)
    tokens = [TYPOS.get(w, w) for w in re.findall(r"[a-z0-9_]+", text)]
    if not DOMAIN.intersection(tokens) and " ".join(tokens) not in {
        "when", "where", "how long", "how much longer", "how soon", "is it on the way",
    }:
        return ""
    return " ".join(w for w in tokens if w in WORDS)


def interpret(question):
    """Conservative coverage checks and offline focus for unambiguous questions."""
    words = set(question.split())
    topics = []
    if words & {"moving", "movement", "moved", "stopped"}:
        topics.append("movement")
    elif words & {"pickup", "picked", "collected"}:
        topics.append("pickup")
    elif words & {"assigned", "assignment", "rider", "driver", "courier", "location"}:
        topics.append("get_rider")
    if (words & {"late", "delay", "delayed", "delays", "overdue", "slow", "stuck"}
            or ("why" in words and "get_rider" in topics)):
        topics.append("get_delay")
    if (words & {"eta", "arrival", "estimate", "until", "till", "soon", "when", "longer"}
            or ("long" in words and "get_delay" not in topics)):
        topics.append("get_eta")
    if not topics:
        if words & {"preparing", "cooking", "preparation", "started"}:
            topics.append("preparation")
        elif words & {"cancelled", "canceled", "cancel"}:
            topics.append("cancellation")
        elif words & {"delivered", "arrived"}:
            topics.append("delivery")
    return topics


def render(f: Facts, sections, question):
    if not question:
        return "Please ask about this order's status, rider, delay or estimated arrival."
    lines = [status(f)["sentence"]]
    for topic in sections or []:
        if topic == "preparation" and f.status in {"PLACED", "ACCEPTED"}:
            lines.append("The kitchen's actual start time is not recorded.")
        elif topic == "pickup" and f.status not in TERMINAL | {"PICKED_UP"}:
            lines.append("Pickup has not been recorded yet.")
        elif topic == "delivery" and f.status != "DELIVERED":
            lines.append("Delivery has not been recorded.")
        elif topic == "cancellation" and f.status != "CANCELLED":
            lines.append("There is no recorded cancellation.")
        elif topic == "movement":
            lines.append(rider(f)["sentence"])
            if f.assigned:
                lines.append("Location reports cannot confirm why a rider might have stopped.")
        elif topic in TOOLS:
            lines.append(TOOLS[topic](f)["sentence"])
    return " ".join(dict.fromkeys(lines))
