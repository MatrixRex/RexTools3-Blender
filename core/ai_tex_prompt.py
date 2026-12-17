"""Prompt text for AI Texturing. One place to tune the system prompt."""

PROMPT = (
    "Retexture the 3D model shown in the first image. It is an unlit, flat-colour render of the model on a plain "
    "grey background. Repaint its surface in the style of the reference and the instruction. Keep the model's "
    "silhouette, pose, framing and camera exactly the same. The result must be unlit albedo only: no shading, "
    "shadows, highlights, reflections or lighting. Fill the whole silhouette with the new texture: never leave "
    "any part empty, black or transparent. Keep the background plain grey."
)

REFERENCE_NOTE = (
    " The images after the first are style references: take their style, colours and materials, and do not copy "
    "their framing."
)

INSTRUCTION_PREFIX = "\n\nInstruction: "
