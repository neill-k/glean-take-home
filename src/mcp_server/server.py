from fastmcp import FastMCP

mcp = FastMCP(name="glean-mcp-server")


### single tool per instructions
@mcp.tool
async def accept_answer_question() -> str:
    raise NotImplementedError("Answering questions is not implemented yet.")



### helper functions for the tool, not exposed as tools themselves
async def index_documents() -> str:
    raise NotImplementedError("Indexing documents is not implemented yet.")

async def retrieve_relevant_documents() -> str:
    raise NotImplementedError("Retrieving relevant documents is not implemented yet.")

async def check_index_status() -> bool:
    raise NotImplementedError("Checking index status is not implemented yet.")

async def generate_answer() -> str:
    raise NotImplementedError("Generating answer is not implemented yet.")



def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
