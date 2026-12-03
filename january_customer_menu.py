"""Private Discord menu and read-only status, unmounted pending owner ports."""
from january_customer_workflow import snowflake
from january_customer_workflow import private_link_command
from january_registration_request import private_registration_request

ACTIONS = (('link', 'Link existing account'), ('register', 'Register new account'),
           ('status', 'Check account status'), ('assistance', 'Request assistance'))
UNAVAILABLE = 'Account service is unavailable. Please contact store staff privately.'
STATUS = {
    'linked': 'Your Hobby Corner account is linked.',
    'unlinked': 'No verified account link was found. You can link an existing account or register.',
    'pending-registration': 'Your registration is pending. Use Register new account to continue.',
    'pending-verification': 'Your account verification is pending.',
    'review': 'Your account needs private staff review.',
}


def _identity(interaction, guild_id):
    guild = snowflake(interaction.guild_id)
    if type(guild_id) is not str or guild != guild_id or interaction.user.bot is not False:
        raise ValueError('Invalid interaction')
    return {'guildId': guild, 'discordUserId': snowflake(interaction.user.id),
            'interactionRef': snowflake(interaction.id)}


async def private_status(interaction, *, guild_id, read_status):
    """The owner port must perform current read/proof checks; no IDs disclosed."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    message = UNAVAILABLE
    try:
        identity = _identity(interaction, guild_id)
        result = await read_status(interaction, dict(identity))
        if result.get('identity') == identity and result.get('admitted') is True:
            message = STATUS.get(result.get('state'), UNAVAILABLE)
    except Exception:
        pass
    await interaction.followup.send(message, ephemeral=True)


def make_discord_view(dispatch):
    """Build the real SDK view without importing/starting the legacy worker."""
    import discord
    view = discord.ui.View(timeout=180)
    for action, label in ACTIONS:
        button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary)
        async def callback(interaction, selected=action):
            await dispatch(interaction, selected)
        button.callback = callback
        view.add_item(button)
    return view


async def private_customer_menu(interaction, *, guild_id, respondent_endpoint,
                                admit_self, link_proposal, request_registration,
                                read_status, view_factory=make_discord_view):
    """Only approved host mounts this entrypoint; never register a command here."""
    try:
        owner = _identity(interaction, guild_id)
    except Exception:
        await interaction.response.send_message(UNAVAILABLE, ephemeral=True)
        return

    async def dispatch(selected_interaction, action):
        try:
            current = _identity(selected_interaction, guild_id)
            if current['discordUserId'] != owner['discordUserId'] or action not in dict(ACTIONS):
                raise ValueError('Invalid menu action')
        except Exception:
            await selected_interaction.response.send_message(UNAVAILABLE, ephemeral=True)
            return
        if action == 'link':
            await private_link_command(selected_interaction, guild_id=guild_id,
                                       admit_self=admit_self, link_proposal=link_proposal)
        elif action == 'register':
            await private_registration_request(selected_interaction, guild_id=guild_id,
                                               respondent_endpoint=respondent_endpoint,
                                               request_registration=request_registration)
        elif action == 'status':
            await private_status(selected_interaction, guild_id=guild_id, read_status=read_status)
        else:
            await selected_interaction.response.send_message(
                'Please contact store staff privately. Do not post account details in public channels.', ephemeral=True)

    view = view_factory(dispatch)
    await interaction.response.send_message('Hobby Corner customer account', view=view, ephemeral=True)
